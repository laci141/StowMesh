import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';

import 'api.dart';
import 'kept_docs.dart';
import 'sound.dart';
import 'step_queue.dart';
import 'steps.dart';
import 'tag_shape.dart';
import 'ui_log.dart';
import 'warehouse_codes.dart';

/// Key-value storage for the server address and tokens (secure storage on the device, memory in tests).
abstract class Store {
  Future<String?> read(String key);
  Future<void> write(String key, String? value);
}

class SecureStore implements Store {
  static const _s = FlutterSecureStorage(aOptions: AndroidOptions(encryptedSharedPreferences: true));

  @override
  Future<String?> read(String key) => _s.read(key: key);

  @override
  Future<void> write(String key, String? value) =>
      value == null ? _s.delete(key: key) : _s.write(key: key, value: value);
}

class MemoryStore implements Store {
  final Map<String, String> values = {};

  @override
  Future<String?> read(String key) async => values[key];

  @override
  Future<void> write(String key, String? value) async =>
      value == null ? values.remove(key) : values[key] = value;
}

class User {
  const User(this.id, this.login, this.displayName, this.lang);

  final int id;
  final String login;
  final String displayName;
  final String? lang;

  User withLang(String? l) => User(id, login, displayName, l);

  static User fromJson(Map<String, dynamic> j) =>
      User(j['id'] as int? ?? 0, j['login'] as String, (j['display_name'] as String?) ?? j['login'] as String,
          j['lang'] as String?);
}

enum Stage { starting, disconnected, loggedOut, loggedIn }

/// A step sent without an answer (it waits for "Retry") whose person was logged out meanwhile — by the server, or
/// after the idle limit with the reader in a pocket. It is kept and sent again with the same id when the same
/// person logs in, so the server writes it at most once (review v16 A6).
class UnsentStep {
  const UnsentStep(this.step, this.userId, [this.label, this.of]);

  final WorkStep step;
  final int? userId;

  /// What the person did, in words ([QueuedStep.label]).
  final String? label;

  /// Its document ([QueuedStep.of]).
  final String? of;
}

/// Who is working on this device: the server, the device token and the logged-in person.
class Session extends ChangeNotifier {
  Session(this.store,
      {ApiClient Function(String server)? clientFactory,
      this.idleLimit = const Duration(minutes: 30), // until the server says otherwise
      DateTime Function()? clock})
      : _newClient = clientFactory ?? ((s) => ApiClient(s)),
        _clock = clock ?? DateTime.now {
    uiLog.sender = _sendUiEvents;
    onServerClock = _keepClock;
  }

  Duration? _keptClock;

  /// The offset of the server's clock on the device; the whole seconds of the Date header are no change.
  void _keepClock(Duration offset) {
    final kept = _keptClock;
    if (kept != null && (offset - kept).abs() < const Duration(seconds: 2)) return;
    _keptClock = offset;
    unawaited(store.write('clock_offset_ms', '${offset.inMilliseconds}').catchError((Object _) => _keptClock = null));
  }

  /// A batch of the record of the app use: with the session token, before login with the device token.
  Future<Map<String, dynamic>?> _sendUiEvents(Map<String, Object?> body) async {
    final client = api, token = _sessionToken ?? _deviceToken;
    if (client == null || token == null) return null;
    return client.post('/v1/ui-events', token: token, body: body);
  }

  final Store store;
  final ApiClient Function(String server) _newClient;
  ApiClient _clientFactory(String server) => _newClient(server)..queueReport = _queueReport;

  /// Steps of other persons waiting on this device for this server, read at the login.
  (int, DateTime?) _othersUnsent = (0, null);

  /// Z102: the steps of everybody waiting on this device; null = nobody is logged in, their queues are not read.
  String? _queueReport() {
    if (!queue.isOpen) return null;
    final (own, since) = queue.unsent;
    final (others, othersSince) = _othersUnsent;
    final oldest = [?since, ?othersSince];
    final age = oldest.isEmpty ? 0 : serverNow().difference(oldest.reduce((a, b) => a.isBefore(b) ? a : b)).inSeconds;
    return '${own + others};${age < 0 ? 0 : age}';
  }

  /// A shared device left alone this long logs the person out (the server ends such a session too). The server
  /// sends its own limit at login; null = no limit.
  Duration? idleLimit;
  final DateTime Function() _clock;
  DateTime? _lastActivity;

  /// The person did something (a step, a screen load). Kept on the device about once a minute, so a restart without
  /// network still knows how long the device was left alone (review run 260).
  void touch() {
    final now = _lastActivity = _clock(), kept = _keptActivity;
    if (kept != null && now.difference(kept) < const Duration(minutes: 1)) return;
    _keptActivity = now;
    unawaited(store.write('last_activity', now.toUtc().toIso8601String()));
  }

  DateTime? _keptActivity;

  Stage stage = Stage.starting;
  ApiClient? api;
  String? _deviceToken;
  String? _sessionToken;
  User? user;
  Set<String> roles = {};
  Set<String> commands = {};

  /// Z92: where goods received without a scanned place go, per warehouse (setting receipt_location).
  List<({int id, String code, int warehouseId})> receiptLocations = const [];

  /// How many warehouses the server has (null = a server before 0.2.0+49 did not say).
  int? warehouses;
  List<int> warehouseIds = const [];

  /// B4: Batch move of the warehouse settings — items (tags and items), tags (tags only) or off; a server before the
  /// setting moved both.
  String batchMove = 'items';

  /// AI review v19 #2 A9: the warehouse of the last place scanned on this device (a server of more warehouses).
  int? lastWarehouse;

  /// The warehouse a scan belongs to: the only one of the server, else the last place scanned here (null = not known).
  int? get scanWarehouseId => warehouseIds.length == 1 ? warehouseIds.first : lastWarehouse;

  /// The step on the way or waiting for "Retry" (set by the work screens) of the logged-in person. It is kept on the
  /// device too, for each server and person, so a restart of the app does not lose its id while its result is unknown
  /// (review v17 V5), and a colleague logging in meanwhile neither sees it nor drops it — it waits for its own person
  /// (review v18 H4).
  UnsentStep? get unsent => _unsent;
  set unsent(UnsentStep? u) {
    final who = u?.userId ?? _unsent?.userId ?? user?.id, server = _home ?? api?.baseUrl;
    _unsent = u;
    if (server == null || who == null) return;
    unawaited(_write(() async {
      await _record(_unsentKey(server, who), u == null ? null : {'step': u.step.toJson(), 'label': ?u.label, 'of': ?u.of});
      if (u != null) await _linesInSteps([u.step.id]);
    }));
  }

  UnsentStep? _unsent;

  /// The ids of the steps sent now, their answers not here yet ([runStep]).
  final onTheWay = <String>{};

  /// Goods not on a receipt written after its screen was left, by the document: the receipt has no line that would show
  /// them, so it says so when it is open, before the same goods are taken again (capability review 427).
  final writtenAway = <String, List<({int? itemId, String label, String text})>>{};

  /// The record of the step without an answer was damaged.
  bool _unsentBroken = false;

  static String _unsentKey(String server, int who) => 'unsent|$server|$who';

  /// The kept step of this person on this server (none for a broken record). A record of the single step kept before
  /// v18 ('unsent_step') moves to its own person.
  Future<UnsentStep?> _readUnsent(String server, int who) async {
    final key = _unsentKey(server, who);
    var j = await _get(key);
    final raw = await store.read(key);
    _unsentBroken = raw != null && raw != 'null' && (j is! Map || WorkStep.fromJson(j['step']) == null);
    if (_unsentBroken) {
      // put aside as a damaged queue is, and said (review v22 A28)
      try {
        await store.write('broken_$key|${_clock().millisecondsSinceEpoch}', raw);
        await _put(key, null);
      } catch (_) {
        // the damaged record stays and is said again
      }
      return null;
    }
    if (j is! Map) {
      final old = await _get('unsent_step');
      if (old is Map && old['server'] == api!.baseUrl && old['user_id'] == who) {
        await _put(_unsentKey(server, who), {'step': old['step']});
        await store.write('unsent_step', null);
        j = old;
      }
    }
    if (j is! Map) return null;
    final step = WorkStep.fromJson(j['step']);
    return step == null ? null : UnsentStep(step, who, j['label'] is String ? j['label'] as String : null, j['of'] is String ? j['of'] as String : null);
  }

  /// Why the person was logged out without asking: 'expired' (server) or 'idle'; the login screen says it.
  String? loggedOutWhy;

  /// Why the device is not connected without anyone disconnecting it: 'revoked' (the server no longer accepts
  /// its token, e.g. a new connection code was issued); the connect screen says it.
  String? disconnectedWhy;

  /// What happened after the login to the step kept from before the logout: ('unsent_ok' | 'unsent_refused' |
  /// 'unsent_unknown' | 'unsent_left' | 'unsent_not_kept' | 'unsent_other' | 'queue_other' | 'queue_broken' | 'queue_elsewhere', error); the home screen
  /// says it until dismissed.
  (String, ApiException?)? notice;

  /// Language chosen on this device before logging in (null = the language of the device system).
  String? deviceLang;

  /// Language of the app: the person's own (kept on the server, follows them to every device), otherwise the one
  /// chosen on this device; null = the language of the device system.
  String? get lang => user?.lang ?? deviceLang;

  /// Token of the logged-in person; every work call uses it.
  String get token => _sessionToken!;

  /// The session token, before login the device token (the app update works before the PIN too).
  String? get anyToken => _sessionToken ?? _deviceToken;

  /// Changes the language: for the logged-in person on the server, before logging in on this device.
  Future<void> setLang(String? code) async {
    if (stage == Stage.loggedIn && user != null) {
      final r = await api!.put('/v1/auth/me/lang', token: _sessionToken!, body: {'lang': code});
      user = user!.withLang(r['lang'] as String?);
    } else {
      deviceLang = code;
      await store.write('lang', code);
    }
    notifyListeners();
  }

  /// Saves the person's sound settings on the server (they follow the person to every device, V-Z5);
  /// they play at once, also when the server did not answer (the next login loads what the server has).
  Future<void> setSounds(SoundPrefs prefs) async {
    Sounds.prefs = prefs;
    await api!.put('/v1/auth/me/prefs', token: _sessionToken!, body: {'sound': prefs.toJson()});
  }

  Future<void> start() async {
    deviceLang = await store.read('lang');
    final offset = int.tryParse(await store.read('clock_offset_ms') ?? '');
    if (offset != null) serverClockOffset = _keptClock = Duration(milliseconds: offset);
    final server = await store.read('server');
    _deviceToken = await store.read('device_token');
    _sessionToken = await store.read('session_token');
    final idle = int.tryParse(await store.read('idle_minutes') ?? '');
    if (idle != null) idleLimit = idle > 0 ? Duration(minutes: idle) : null;
    if (server == null || _deviceToken == null) {
      _set(Stage.disconnected);
      return;
    }
    api = _clientFactory(server);
    if (_sessionToken != null) {
      try {
        await _loadMe();
        await _findHome();
        _unsent = await _readUnsent(_home!, user!.id);
        await _openQueue();
        _sayElsewhere();
        touch();
        _keptAfterRestart();
        _set(Stage.loggedIn);
        return;
      } on ApiException catch (e) {
        if (e.isLoggedOut) await _dropSession();
        // without network (review run 260): the person logged in before the restart goes on from what the device
        // kept — the queue opens and keeps the scans; the server checks the session again when it answers
        if (e.isUnanswered && await _restoreKept()) return;
        // who is logged in is unknown: log in again — and do not wait out a second timeout
        if (e.isNetwork) return _set(Stage.loggedOut);
      }
    }
    if (await _deviceRevoked()) return;
    _set(Stage.loggedOut);
  }

  /// Asks the server whether it still accepts the device token; when it does not, the device goes back to the
  /// connect screen at once — instead of a login screen where every PIN fails. Without network nothing changes.
  Future<bool> _deviceRevoked() async {
    try {
      await api!.get('/v1/auth/me', token: _deviceToken!);
      return false;
    } on ApiException catch (e) {
      if (!_isRevoked(e)) return false;
    }
    await disconnect(why: 'revoked');
    return true;
  }

  static bool _isRevoked(ApiException e) => e.status == 401 && e.code == 'invalid_token';

  /// Connects the device: checks that the server answers and the device token is valid.
  Future<void> connect(String server, String deviceToken) async {
    final client = _clientFactory(server);
    final me = await client.get('/v1/auth/me', token: deviceToken.trim());
    if (me['user_id'] != null) {
      throw ApiException(403, 'device_token_required', 'This is not a device token');
    }
    api = client;
    _home = null;
    if (deviceToken.trim() != _deviceToken) {
      _unsent = null;
      await _dropDrafts(); // a new registration: no drafts of the old one, the steps not sent yet stay
    }
    _deviceToken = deviceToken.trim();
    await store.write('server', client.baseUrl);
    await store.write('device_token', _deviceToken);
    await _dropSession();
    disconnectedWhy = null;
    _set(Stage.loggedOut);
  }

  /// Lines collected on a screen and not sent yet (review v17 S3): kept on the device for each server, person and
  /// screen at every change, so a forced logout or a restart does not lose them; another person never sees them.
  String? _draftKey(String screen) {
    final server = _home ?? api?.baseUrl, who = user?.id; // its rows are of one database (Z107), as those of the queue
    return server == null || who == null ? null : 'draft|$server|$who|$screen';
  }

  /// Where the lines kept before the server had its number still are ([_moveDrafts]).
  String _oldDraftKey(String screen) => 'draft|${api?.baseUrl}|${user?.id}|$screen';
  final _draftFrom = <String, String>{};

  Future<void> _drafts = Future.value(); // writes one after another: the list of keys is read and written

  Future<Map<String, dynamic>?> readDraft(String screen) async {
    final k = _draftKey(screen);
    if (k == null) return null;
    for (final from in [k, _oldDraftKey(screen)]) { // what could not be moved yet is offered where it is
      final j = await _get(from);
      if (j is! Map<String, dynamic>) continue;
      final left = _notInStep(j, (id) => _stepsKept.contains(id) || [?_unsent, for (final b in _behind) b.$2].any((u) => u.step.id == id));
      if (left == null) continue;
      _draftFrom[screen] = from;
      return left;
    }
    return null;
  }

  /// The steps whose own record is on the device, or was: the lines of a draft with the id of one of them ('step') are in
  /// that step. Until then the draft is their only record, also while the server is asked about an older step before the
  /// new one is kept (capability review 491).
  final _stepsKept = <String>{};

  /// What is left of [draft] once its step is kept: the lines behind those in it ('sent'), or nothing.
  static Map<String, dynamic>? _notInStep(Map<String, dynamic>? draft, bool Function(Object? id) kept) {
    if (draft == null || !kept(draft['step'])) return draft;
    final left = (draft['lines'] as List).skip(draft['sent'] as int).toList();
    return left.isEmpty ? null : ({...draft, 'lines': left}..remove('step')..remove('sent')..remove('held'));
  }

  /// The steps [ids] have their own record on the device now.
  Future<void> stepsKept(Iterable<String> ids) => _write(() => _linesInSteps(ids)).catchError((Object _) {}); // [readDraft] knows it, too

  Future<void> _linesInSteps(Iterable<String> ids) async {
    _stepsKept.addAll(ids);
    for (final k in await _draftKeys()) {
      if (!k.startsWith('draft|')) continue;
      final Object? j;
      try {
        j = jsonDecode(await store.read(k) ?? 'null');
      } on FormatException {
        continue;
      }
      if (j is! Map<String, dynamic> || !_stepsKept.contains(j['step'])) continue;
      final left = _notInStep(j, _stepsKept.contains);
      if (left == null) _draftFrom.removeWhere((_, at) => at == k);
      await _record(k, left);
    }
  }

  /// [draft] null = nothing kept any more (sent, or dropped by the person). Lines read from the old place stay there
  /// until the next login moves them: two records of the same lines would offer them again after they were sent.
  Future<void> saveDraft(String screen, Map<String, Object?>? draft) {
    final at = _draftAt(screen);
    if (at == null) return Future.value();
    if (draft == null) _draftFrom.remove(screen);
    return _write(() => _record(at, _notInStep(draft, _stepsKept.contains))).catchError((Object _) {}); // a full device: only on the screen
  }

  String? _draftAt(String screen) {
    final k = _draftKey(screen), old = _oldDraftKey(screen);
    return k != null && _draftFrom[screen] == old ? old : k;
  }

  /// The server refused [step] and its screen still has the lines: the whole [draft] is on the device before the record of
  /// the step goes (capability review 493). It names the step until the screen keeps it again, so a reader switched off
  /// with both records there does not offer the lines twice.
  Future<void> _linesBack(WorkStep step, String screen, Map<String, Object?> draft) {
    final at = _draftAt(screen);
    if (at == null) return Future.value();
    return _write(() async {
      _stepsKept.remove(step.id);
      // its name goes into the list first: a draft the list does not name would not be compared with the steps kept
      await store.write('draft_keys', jsonEncode([...{...await _draftKeys(), at}]));
      await _record(at, draft);
    }).catchError((Object _) {}); // a full device: only on the screen
  }

  /// A record kept for this device registration (drafts, kept steps); a new registration drops them all.
  Future<Object?> _get(String k) async {
    await _drafts;
    try {
      return jsonDecode(await store.read(k) ?? 'null');
    } on FormatException {
      return null;
    }
  }

  Future<void> _put(String k, Object? value) => _write(() => _record(k, value));

  Future<void> _record(String k, Object? value) async {
    final keys = await _draftKeys();
    value == null ? keys.remove(k) : keys.add(k);
    await store.write(k, value == null ? null : jsonEncode(value));
    await store.write('draft_keys', jsonEncode(keys.toList()));
  }

  /// One write after another; one that fails (a full device) tells its caller and does not stop the next (v20 A4).
  Future<void> _write(Future<void> Function() work) {
    final done = _drafts.then((_) => work());
    _drafts = done.catchError((Object _) {});
    return done;
  }

  Future<Set<String>> _draftKeys() async {
    try {
      final j = jsonDecode(await store.read('draft_keys') ?? '[]');
      return j is List ? {for (final k in j) '$k'} : {};
    } on FormatException {
      return {};
    }
  }

  /// A new registration of the device drops the drafts of the old one. The steps not sent yet (the queues and the
  /// step without an answer) stay for their server and person: the goods are already moved, and a new connection code
  /// after "the reader has a problem" must not lose a morning of work (review v20 A3).
  Future<void> _dropDrafts() => _write(() async {
        final steps = <String>[];
        for (final k in await _draftKeys()) {
          _isStep(k) ? steps.add(k) : await store.write(k, null);
        }
        try {
          await store.write('draft_keys', steps.isEmpty ? null : jsonEncode(steps));
        } on Object {
          // a full device: the list names dropped drafts too, that does no harm
        }
        await kept.dropAll();
      });

  /// Disconnect by the person ([why] null), or 'revoked' when the server no longer accepts the device token.
  Future<void> disconnect({String? why}) async {
    final t = _sessionToken, client = api;
    _unsent = null; // its record stays for the next login of the person (review v20 A3)
    await _dropDrafts();
    await _dropSession();
    // end the session on the server too, but do not wait for it: without network the device would hang for the
    // whole timeout (the session then expires on the server by itself)
    if (t != null && client != null) unawaited(_endOnServer(client, t));
    await store.write('server', null);
    await store.write('device_token', null);
    _deviceToken = null;
    api = null;
    disconnectedWhy = why;
    _set(Stage.disconnected);
  }

  /// Login with the typed login, or with the scanned personal card ([badge]) instead of it.
  Future<void> login(String login, String pin, {String? badge}) async {
    final who = badge != null ? {'badge': badge} : {'login': login.trim()};
    final Map<String, dynamic> r;
    try {
      r = await api!.post('/v1/auth/login', token: _deviceToken!, body: {...who, 'pin': pin});
    } on ApiException catch (e) {
      if (!_isRevoked(e)) rethrow;
      await disconnect(why: 'revoked'); // the login call carries only the device token: it is the one the server refused
      return;
    }
    _sessionToken = r['token'] as String;
    await store.write('session_token', _sessionToken);
    final idle = r['idle_minutes'];
    if (idle is int) {
      idleLimit = idle > 0 ? Duration(minutes: idle) : null;
      await store.write('idle_minutes', '$idle');
    }
    await _loadMe();
    await _findHome();
    _unsent = await _readUnsent(_home!, user!.id); // only this person's own kept step (review v18 H4)
    touch();
    loggedOutWhy = null;
    await _openQueue();
    await _sendUnsent();
    _nextUnsent();
    await _drafts; // its record is off the device before the login ends
    if (queue.broken || _unsentBroken) notice = ('queue_broken', null);
    if (notice == null && await _othersKept(_home!, user!.id)) notice = ('unsent_other', null);
    if (notice == null && _othersUnsent.$1 > 0) notice = ('queue_other', null);
    _sayElsewhere();
    _set(Stage.loggedIn);
  }

  /// Z107: what the steps on this device belong to — the number of the installation, so they find their server at a new
  /// address and never go to another database at the same address (review v21 A8); the address of a server before it.
  /// Set at the login, so it does not change under an open queue.
  String? _home;
  String? _installation;

  Future<void> _findHome() async {
    final url = api!.baseUrl, number = _installation, who = user!.id;
    _home = number == null ? url : 'inst:$number';
    api!.installation = number;
    _draftFrom.clear(); // the lines may be moved now
    if (number == null) return;
    final left = <String>{};
    await _write(() => _moveRecords(url, _home!, left)).catchError((Object _) {});
    // the device could not write the person's own steps (full): they are worked with where they are, the next login
    // tries again; those of a colleague that stayed there are not hidden from this person (review v22 A28)
    if (left.contains('queue|$url|$who') || left.contains('unsent|$url|$who')) {
      _home = url;
    } else {
      await _write(() => _moveDrafts(url, _home!)).catchError((Object _) {});
    }
  }

  /// The lines collected by an app that kept them under the address of the server. The list is written before the copy,
  /// so a full device leaves only the old record; the same lines at both places = the app ended before the old one went.
  Future<void> _moveDrafts(String url, String home) async {
    final keys = await _draftKeys();
    for (final k in [...keys.where((k) => k.startsWith('draft|$url|'))]) {
      final to = 'draft|$home|${k.substring('draft|$url|'.length)}';
      final lines = await store.read(k), there = await store.read(to);
      // both have lines (an older server for a while): the other is offered after it
      if (lines != null && there != null && there != lines) continue;
      if (lines != null && there == null) {
        await store.write('draft_keys', jsonEncode({...keys, to}.toList()));
        await store.write(to, lines);
      }
      if (lines != null) keys.add(to);
      await store.write(k, null);
      keys.remove(k);
    }
    await store.write('draft_keys', jsonEncode(keys.toList()));
  }

  /// The steps kept before the server had its number: under its address. [left] = the records that could not be moved; of
  /// one person both stay together. The list of the records is written before the old ones go: nothing is out of it.
  Future<void> _moveRecords(String url, String home, Set<String> left) async {
    final keys = await _draftKeys();
    final old = [for (final k in keys) if (k.startsWith('queue|$url|') || k.startsWith('unsent|$url|')) k]..sort();
    if (old.isEmpty) return;
    left.addAll(old);
    final copied = <String, String>{}, before = <String, String?>{};
    for (final k in old) {
      final who = k.substring(k.lastIndexOf('|') + 1), kind = k.substring(0, k.indexOf('|')), to = '$kind|$home|$who';
      if (kind == 'unsent' && left.contains('queue|$url|$who') && !copied.containsKey('queue|$url|$who')) continue;
      final from = await store.read(k), there = await store.read(to);
      try {
        if (from != null) {
          await store.write(to, there == null ? from : (kind == 'queue' ? StepQueue.joined(from, there) ?? there : there));
        }
        copied[k] = to;
        before[k] = there;
      } catch (_) {
        // the queue is worked with where it was: its copy at the new place would come back from before that work
        // (a step dropped since, an instruction shown since)
        final q = 'queue|$url|$who';
        if (copied.remove(q) != null) await store.write('queue|$home|$who', before[q]);
      }
    }
    await store.write('draft_keys', jsonEncode({...keys, ...copied.values}.toList()));
    for (final k in copied.keys) {
      await store.write(k, null);
      left.remove(k);
    }
    await store.write('draft_keys', jsonEncode({...keys.where((k) => !copied.containsKey(k)), ...copied.values}.toList()));
  }

  /// Steps on this device for another server (another installation), of anybody: they wait for it.
  int stepsElsewhere = 0;

  static bool _isStep(String k) => k.startsWith('queue|') || k.startsWith('unsent|');

  /// Those still under the address of this server only could not be moved yet ([_moveRecords]).
  bool _isElsewhere(String k) =>
      _isStep(k) &&
      ![_home, api?.baseUrl, 'inst:$_installation'].any((h) => k.startsWith('queue|$h|') || k.startsWith('unsent|$h|'));

  void _sayElsewhere() {
    if (notice == null && stepsElsewhere > 0) notice = ('queue_elsewhere', null);
  }

  /// The steps for another server are dropped (a lead confirmed it, e.g. those of a trial that ended).
  Future<void> dropElsewhere() async {
    await _write(() async {
      final keys = await _draftKeys();
      for (final k in [...keys.where(_isElsewhere)]) {
        await store.write(k, null);
        keys.remove(k);
      }
      await store.write('draft_keys', jsonEncode(keys.toList()));
    });
    stepsElsewhere = 0;
    notice = null;
    notifyListeners();
  }

  /// A step of another person kept on this server: it waits for them, this person is only told that the previous
  /// person's last step may not have gone through (review v16 A6) — nothing of it is shown or sent (review v18 H4).
  Future<bool> _othersKept(String server, int who) async {
    final own = _unsentKey(server, who), others = 'unsent|$server|';
    await _drafts;
    if ((await _draftKeys()).any((k) => k.startsWith(others) && k != own)) return true;
    final old = await _get('unsent_step');
    return old is Map && old['server'] == api!.baseUrl && old['user_id'] != who;
  }

  /// Steps of another person wait in the queue of this device (review v20 A22): only their own login sends them.
  Future<void> _readOthersQueue(String server, int who) async {
    final own = StepQueue.keyOf(server, who);
    var steps = 0;
    DateTime? since;
    stepsElsewhere = 0;
    for (final k in await _draftKeys()) {
      if (_isElsewhere(k)) stepsElsewhere += k.startsWith('queue|') ? StepQueue.unsentIn(await store.read(k)).$1 : 1;
      if (!k.startsWith('queue|$server|') || k == own) continue;
      final (n, at) = StepQueue.unsentIn(await store.read(k));
      steps += n;
      if (at != null && (since == null || at.isBefore(since))) since = at;
    }
    _othersUnsent = (steps, since);
  }

  /// The step kept from before the logout: again with its id for the same person, never under another name.
  /// While its result is unknown (another outage) the step stays kept with the same id and the home screen offers
  /// to send it again (review v17 V5). A step of another person waits for them (review v18 H4).
  Future<void> _sendUnsent() async {
    final u = unsent;
    if (u == null || u.userId != user?.id) return;
    if (queue.hasNext) {
      // one order for all steps (review v20 A2, v21 A16): the older ones waiting in the queue go first
      await flushQueue().timeout(const Duration(seconds: 5), onTimeout: () {});
      if (_unsent != u) return; // the person logged out meanwhile
      if (queue.hasNext) {
        notice = ('unsent_unknown', null);
        return;
      }
    }
    try {
      await runStep(this, u.step);
      unawaited(kept.stale(null)); // a copy made since its screen was left does not have it
      if (!settled(u.step)) notice = ('unsent_ok', null);
    } on ApiException catch (e) {
      if (e.isUnanswered || e.isLoggedOut) {
        notice = ('unsent_unknown', null);
      } else {
        // its record goes only once the queue has it: its lines are nowhere else (review run 355)
        if (await queue.keepRefused(u.step, e, label: u.label, of: u.of)) settled(u.step);
        notice = ('unsent_refused', e);
      }
    }
  }

  /// The record of [step] is not needed any more; that of another step, older or sent meanwhile, stays (review run 356).
  /// true = a step left behind it is the kept one now. [back]: the draft of the open screen its lines go back to.
  bool settled(WorkStep step, {(String, Map<String, Object?>)? back}) {
    if (_unsent?.step.id != step.id) return false;
    // a full device had no room for its record
    unawaited(back == null ? stepsKept([step.id]) : _linesBack(step, back.$1, back.$2));
    unsent = null;
    if (const {'unsent_unknown', 'unsent_left', 'unsent_not_kept'}.contains(notice?.$1)) {
      notice = null; // of this step: its answer came after its screen was left
      scheduleMicrotask(notifyListeners);
    }
    return _nextUnsent();
  }

  /// Steps never sent because the device could not set the older one aside, their screens left (review run 357), with
  /// the server and person they belong to. Only in memory: the device cannot write.
  final _behind = <(String, UnsentStep)>[];

  void leftBehind(UnsentStep u) {
    final server = _home ?? api?.baseUrl, who = u.userId;
    if (server == null || who == null) return;
    if (stage != Stage.loggedIn && loggedOutWhy == null && !u.step.hasGoods) return; // as [logout]
    _behind.add((_unsentKey(server, who), u));
    if (stage == Stage.loggedIn && _nextUnsent()) scheduleMicrotask(notifyListeners); // called from dispose
  }

  /// The next step left behind takes the free place of the kept one; the home screen offers to send it.
  bool _nextUnsent() {
    final server = _home ?? api?.baseUrl, who = user?.id;
    if (_unsent != null || server == null || who == null) return false;
    final i = _behind.indexWhere((b) => b.$1 == _unsentKey(server, who));
    if (i < 0) return false;
    unsent = _behind.removeAt(i).$2;
    notice = ('unsent_left', null);
    return true;
  }

  /// Steps with goods kept outside the queue (said before a logout).
  int get unsentGoods => [?_unsent, for (final b in _behind) if (b.$2.userId == user?.id) b.$2].where((u) => u.step.hasGoods).length;

  /// "Send again" on the home screen: the kept step with its own id.
  Future<void> retryUnsent() async {
    await _sendUnsent();
    notifyListeners();
  }

  /// The app started with the person still logged in and a kept step of theirs: its result is unknown — the home
  /// screen offers to send it again (never on its own).
  void _keptAfterRestart() {
    if (_unsent != null) notice = ('unsent_unknown', null);
  }

  /// A work screen closed while its step had no answer (AI review v19 S6): the step stays kept with its own id and
  /// the home screen offers to check it and send it again — never a new step.
  void keptOnLeave() {
    if (_unsent == null) return;
    notice = ('unsent_left', null);
    scheduleMicrotask(notifyListeners); // called from dispose: the tree is locked now
  }

  /// The person closed the notice. There is room for one: a step without an answer said before it comes back, with
  /// "Send again" (review v22 A12).
  void closeNotice() => notice = _unsent == null ? null : ('unsent_left', null);

  /// The person goes on without the answer to the kept step (closes its notice, sends another step): with goods it
  /// waits in "Not through", where it goes again or is dropped and the server told (review run 353). false = the device
  /// could not write it there (full): it stays as it is and the home screen says so (review run 355).
  Future<bool> setUnsentAside() async {
    final u = _unsent;
    if (u == null) return true;
    if (await queue.keepAside(u.step, label: u.label, of: u.of)) {
      settled(u.step);
      return true;
    }
    notice = ('unsent_not_kept', null);
    notifyListeners();
    return false;
  }

  /// Before [q] goes again from "Not through": the step with which its goods were entered again and which still has no
  /// answer waits there too, else "Retry" would write them twice (capability review 473). false = [q] does not go: the
  /// answer came meanwhile and its card says something else now, or the device could not write it.
  Future<bool> laterAside(QueuedStep q) async {
    final u = _unsent;
    if (u == null || !q.repeatedBy.contains(u.step.id)) return true;
    while (onTheWay.contains(u.step.id)) {
      await Future<void>.delayed(const Duration(milliseconds: 300)); // its request is bounded
    }
    return _unsent == u && await setUnsentAside();
  }

  /// Logout by the person ([why] null), or after the idle limit ('idle'). A step without an answer waits for their next
  /// login; one without goods only after the idle limit.
  Future<void> logout({String? why}) async {
    final t = _sessionToken, client = api;
    loggedOutWhy = why;
    if (why == null && _unsent?.step.hasGoods != true) unsent = null;
    if (why == null) _behind.removeWhere((b) => b.$2.userId == user?.id && !b.$2.step.hasGoods);
    notice = null;
    await _dropSession();
    _set(Stage.loggedOut);
    if (t != null && client != null) await _endOnServer(client, t);
  }

  static Future<void> _endOnServer(ApiClient client, String token) async {
    try {
      await client.post('/v1/auth/logout', token: token);
    } on ApiException {
      // the session expires on the server anyway
    }
  }

  /// Call from screens when the server says the session is no longer valid (401).
  Future<void> sessionExpired() async {
    loggedOutWhy = 'expired';
    notice = null;
    await _dropSession();
    _set(Stage.loggedOut);
  }

  bool can(String command) => commands.contains(command);

  /// Loads again who is logged in and which commands they may call — the menu follows a new app or server
  /// version without logging out. Without network nothing changes; an expired session goes to the login.
  Future<void> refresh() async {
    if (stage != Stage.loggedIn || _sessionToken == null) return;
    final last = _lastActivity, limit = idleLimit;
    if (last != null && limit != null && _clock().difference(last) > limit) {
      await logout(why: 'idle'); // back on a shared device after a long pause: the next person must log in
      return;
    }
    final before = commands;
    try {
      await _loadMe();
    } on ApiException catch (e) {
      if (e.isLoggedOut) await sessionExpired();
      return;
    }
    unawaited(syncCodes());
    if (before.length != commands.length || !before.containsAll(commands)) notifyListeners();
  }

  Future<void> _loadMe() async {
    final me = await api!.get('/v1/auth/me', token: _sessionToken!);
    _applyMe(me);
    final kept = jsonEncode({'server': api!.baseUrl, 'me': me});
    if (kept != _keptMe) {
      _keptMe = kept;
      await store.write('me', kept);
    }
  }

  String? _keptMe;

  /// The app restarted without network with a session kept on the device: who is logged in and what they may do
  /// come from the last answer of the server kept with it (only for the same server; a session dropped by a logout
  /// takes it along). A device left alone past the idle limit logs the person out as [refresh] does.
  Future<bool> _restoreKept() async {
    final Object? j;
    try {
      j = jsonDecode(await store.read('me') ?? 'null');
    } on FormatException {
      return false;
    }
    if (j is! Map || j['server'] != api!.baseUrl || j['me'] is! Map<String, dynamic>) return false;
    final last = DateTime.tryParse(await store.read('last_activity') ?? ''), limit = idleLimit;
    if (last != null && limit != null && _clock().difference(last) > limit) {
      loggedOutWhy = 'idle';
      await _dropSession();
      _set(Stage.loggedOut);
      return true;
    }
    try {
      _applyMe(j['me'] as Map<String, dynamic>);
    } on Object {
      return false; // a broken record: log in again
    }
    await _findHome();
    _unsent = await _readUnsent(_home!, user!.id);
    queue.online = false;
    await _openQueue();
    touch();
    _keptAfterRestart();
    _set(Stage.loggedIn);
    return true;
  }

  /// The server takes the item of a step (`step_item_id`, review v22 A5); an older one refuses an unknown field.
  bool stepItem = false;

  void _applyMe(Map<String, dynamic> me) {
    stepItem = me['step_item'] == true;
    queue.tellsSettled = me['told_settled'] == true;
    user = User.fromJson({...(me['user'] as Map<String, dynamic>), 'id': me['user_id']});
    _installation = me['installation'] is String ? me['installation'] as String : null;
    roles = {for (final r in me['roles'] as List) r as String};
    commands = {for (final c in me['commands'] as List) c as String};
    uiLog.sessionId = me['session_id'] as int?;
    receiptLocations = [
      for (final l in (me['receipt_locations'] as List? ?? const []).cast<Map<String, dynamic>>())
        (id: l['location_id'] as int, code: '${l['code']}', warehouseId: l['warehouse_id'] as int),
    ];
    warehouses = me['warehouse_ids'] is List ? (me['warehouse_ids'] as List).length : null;
    warehouseIds = [for (final w in me['warehouse_ids'] as List? ?? const []) w as int];
    if (!warehouseIds.contains(lastWarehouse)) lastWarehouse = null;
    tagRe.foreign = [for (final p in (me['tag_patterns'] as List? ?? const [])) '$p'];
    batchMove = me['batch_move'] is String ? me['batch_move'] as String : 'items';
    final prefs = me['prefs'];
    Sounds.prefs = SoundPrefs.fromJson(prefs is Map ? prefs['sound'] : null);
    if (me['ui_events'] is bool) uiLog.setEnabled(me['ui_events'] as bool); // the server decides about the record
    // B2 offline: limits of the queue from the warehouse settings; a server before the queue keeps none (online only)
    final off = me['offline'];
    queue.maxSteps = off is Map && off['max_steps'] is int ? off['max_steps'] as int : 0;
    queue.maxAge = Duration(hours: off is Map && off['max_hours'] is int ? off['max_hours'] as int : 8);
  }

  /// B2 offline (design 20, chapter 4): the steps of the logged-in person kept on the device without network.
  late final StepQueue queue = StepQueue(store, write: _put)
    ..onOnline = ((_) => Sounds.cue(Cue.attention))
    ..onLoggedOut = (() {
      if (stage == Stage.loggedIn) unawaited(sessionExpired()); // review v21 A20: else nobody knows the queue stands
    })
    ..ask = _askStep
    ..sentListeners.add(_sent);

  void _sent(QueuedStep q, Map<String, dynamic> r) {
    if (q.inCopy && r['needs_recount'] != true) return;
    if (q.step.command != StepQueue.dropCommand) {
      // sent again from "Not through": a step kept apart does not say its document, and of a move the ramp may get a
      // row the copy does not foretell (review run 359)
      // nor does it know that the server wants an item counted again (review v22 A24)
      final foretold = !q.doc.startsWith('step:') &&
          !(q.again && KeptDocs.takes('list:putaway', q.doc)) &&
          r['needs_recount'] != true;
      return unawaited(foretold ? kept.written(q) : kept.stale(q.doc));
    }
    // the person was told to take the goods back, the server has them moved - or the office settled them (review v23 A1)
    if (r['status'] != 'written' && r['status'] != 'settled') return;
    unawaited(kept.stale(q.of)); // the copy was made while nobody knew that
    notice = (r['status'] == 'written' ? 'drop_written' : 'drop_settled', null);
    notifyListeners();
  }

  /// Review v21 A7: null = the server answers nothing now, it is not this step.
  Future<StepState?> _askStep(WorkStep step) async {
    final client = api, token = _sessionToken;
    if (client == null || token == null) return null;
    try {
      final r = await client.get('/v1/sync/steps', token: token, query: {'step_id': [step.id], 'results': true});
      final result = r['results'] is Map ? (r['results'] as Map)[step.id] : null;
      if (result is! Map<String, dynamic>) return (written: (r['written'] as List).contains(step.id), result: null);
      // settled by the office or dropped: the step itself was not written
      if (step.command != StepQueue.dropCommand) {
        if (result['status'] == 'settled') return (written: false, result: result);
        if (result['status'] == 'dropped') return (written: false, result: null);
      }
      return (written: true, result: result);
    } on ApiException catch (e) {
      // a server before this question answers, too
      return e.status == 404 && !e.isUnanswered ? (written: false, result: null) : null;
    }
  }

  /// The office may have settled a step of "Not through" after its refusal and nothing tells the scanner: asked before
  /// the person is told what to do with the goods (capability review 415). Without an answer in a few seconds they are
  /// told what the scanner knows; a later answer still changes it.
  Future<void> askSettled() => _askSettled().timeout(const Duration(seconds: 3), onTimeout: () {});

  Future<void> _askSettled() async {
    final client = api, token = _sessionToken, ids = queue.maybeSettled;
    if (client == null || token == null) return;
    try {
      for (var k = 0; k < ids.length; k += 100) { // a longer address is refused by a proxy (v20 A26)
        final r = await client.get('/v1/sync/steps',
            token: token, query: {'step_id': ids.skip(k).take(100).toList(), 'results': true});
        final results = r['results'];
        if (results is! Map) return; // a server before this question
        await queue.officeSettled({
          for (final e in results.entries)
            if (e.value is Map && (e.value as Map)['status'] == 'settled') '${e.key}',
        });
      }
    } on ApiException {
      // no network, or a server before this question
    }
  }

  /// B2 offline (review run 263): the last loaded documents of the work screens, for a restart without network.
  final kept = KeptDocs();

  /// Sends the queue in the background (also after a login and when the network is back).
  Future<void> flushQueue() => queue.flush((step) async {
        final token = _sessionToken;
        try {
          return await runStep(this, step);
        } on ApiException catch (e) {
          // sent under a session that ended meanwhile, the person is logged in again: it goes once more
          if (e.isLoggedOut && token != _sessionToken) throw ApiException(0, 'network', e.message);
          rethrow;
        }
      });

  Future<void> _openQueue() async {
    await _drafts;
    await _readOthersQueue(_home!, user!.id);
    await queue.open(_home!, user!.id);
    // switched off between the record of a step and that of its lines: before anything is sent and forgotten
    await stepsKept([?_unsent?.step.id, for (final q in queue.steps) q.step.id]);
    if (queue.broken || _unsentBroken) notice = ('queue_broken', null);
    kept.open(_home!, user!.id);
    unawaited(flushQueue());
    codes.open(_home!);
    unawaited(syncCodes());
  }

  /// B2 (design 20 chapter 5): the codes of the warehouses of the person kept on the device for a scan without the
  /// network — on a server with the queue (offline steps) only.
  final codes = WarehouseCodes();

  /// Brings the kept codes up to date (at most every few minutes; after a login and with each refresh).
  Future<void> syncCodes({bool force = false}) async {
    final token = _sessionToken, client = api;
    if (token == null || client == null || queue.maxSteps <= 0) return;
    for (final wh in {...warehouseIds, ?lastWarehouse}) {
      await codes.sync((p, q) => client.get(p, token: token, query: q), wh, force: force);
    }
  }

  Future<void> _dropSession() async {
    queue.close(); // kept on the device for the next login of the same person
    kept.close();
    api?.installation = null; // the device token may log in to any server
    _sessionToken = null;
    user = null;
    roles = {};
    commands = {};
    receiptLocations = const [];
    warehouses = null;
    warehouseIds = const [];
    lastWarehouse = null;
    tagRe.foreign = const [];
    uiLog.sessionId = null;
    Sounds.prefs = SoundPrefs.defaults; // the next person on this device gets their own
    _keptMe = null;
    await store.write('me', null);
    await store.write('session_token', null);
  }

  void _set(Stage s) {
    stage = s;
    notifyListeners();
  }
}
