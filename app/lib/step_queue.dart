import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';

import 'api.dart';
import 'session.dart' show MemoryStore, Store;
import 'steps.dart';

/// A step in the queue of the device: the step itself (its id and the time of the scan stay), the key of its
/// document and, after the server refused it, why.
class QueuedStep {
  QueuedStep(this.step, this.doc, {this.label, this.shown, this.refused});

  final WorkStep step;

  /// The document the step belongs to ('receipt:12', 'count:7', 'run:3', 'task:5', 'tag:TG…'): a refused step holds
  /// back only the later steps of its own document.
  final String doc;

  /// What the person did, in their words ("3 pcs · SKU-1 · A-01-02"): the list "Not through" names the step by it.
  final String? label;

  /// What the screen needs to show the step again after a reload or a restart (e.g. the SKU of a new item counted).
  final Map<String, Object?>? shown;

  /// {status, code, message, lang} of the refusal; null = waits to be sent.
  Map<String, Object?>? refused;

  /// Its record is being written to the device; the queue sends it only after that (review v20 A4).
  Future<void>? _saving;

  Map<String, Object?> toJson() => {'step': step.toJson(), 'doc': doc, if (label != null) 'label': label, if (shown != null) 'shown': shown, if (refused != null) 'refused': refused};

  static QueuedStep? fromJson(Object? j) {
    if (j is! Map || j['doc'] is! String) return null;
    final step = WorkStep.fromJson(j['step']);
    if (step == null) return null;
    final r = j['refused'];
    return QueuedStep(step, j['doc'] as String,
        label: j['label'] is String ? j['label'] as String : null,
        shown: j['shown'] is Map ? Map<String, Object?>.from(j['shown'] as Map) : null,
        refused: r is Map ? Map<String, Object?>.from(r) : null);
  }
}

typedef StepSender = Future<Map<String, dynamic>> Function(WorkStep step);

/// B2 offline (design 20, chapter 4): the steps of a person whose result the screen could foretell from the data of
/// the task go here, and the screen goes on at once. The queue sends them in the background strictly in order, one
/// at a time, each with its own id (the server writes a step at most once) and the time of its scan. Without an
/// answer it tries again later (1 s … 30 s); a logout (401) waits for the login of the same person. A step the server
/// refused stays here ("Not through") with its reason and holds back the later steps of its document only — the
/// other documents go on. One queue for each server and person, kept on the device: it outlives a restart, a logout
/// and an update of the app, and a colleague logging in meanwhile neither sees nor sends it (review v18 H4).
class StepQueue extends ChangeNotifier {
  StepQueue(this.store,
      {this.maxSteps = 2000,
      this.maxAge = const Duration(hours: 8),
      DateTime Function()? clock,
      Future<void> Function(String key, Object? json)? write})
      : _clock = clock ?? serverNow, // the steps carry the time of the server: a wrong clock of the device does not age them
        _write = write ?? ((k, j) => store.write(k, j == null ? null : jsonEncode(j)));

  final Store store;

  /// Writes the record of the queue (the session keeps it among the records of the device registration, so a new
  /// registration drops it).
  final Future<void> Function(String key, Object? json) _write;

  /// Limits of the warehouse (settings offline_max_steps, offline_max_hours): at the limit no new step goes into the
  /// queue (the screen works online as before), from 80 % the app warns.
  int maxSteps;
  Duration maxAge;
  final DateTime Function() _clock;

  final _steps = <QueuedStep>[];
  String? _key;

  /// The last attempt reached the server (false = no network: the steps wait).
  bool get online => _online;
  set online(bool v) {
    if (v == _online) return;
    _online = v;
    onOnline?.call(v); // design 20, 7: one short notice when the device goes offline and back, not at each scan
    notifyListeners();
  }

  bool _online = true;
  void Function(bool online)? onOnline;

  /// The server logged the person out: the queue waits for the login of the same person.
  bool waitsForLogin = false;
  VoidCallback? onLoggedOut;

  /// Called after the server took a step: a screen of its document may want its answer (e.g. counting: "count
  /// again", the goods moved before a late count, design 20 4.3).
  final sentListeners = <void Function(QueuedStep q, Map<String, dynamic> result)>[];

  Future<void>? _flushing;
  Timer? _retry;
  int _failures = 0;

  /// How many times the server itself failed (500) on a step while it answered: a step it can never process must not
  /// hold the whole queue back for good — after [maxServerErrors] it goes to "Not through" (its id stays).
  static const maxServerErrors = 8;
  final _serverErrors = <String, int>{};

  /// The record of the queue could not be read (cut or damaged): it was put aside on the device, not overwritten
  /// (review v20 A3); the session says so.
  bool broken = false;

  /// [server] = the installation of the server, or its address (Session._home).
  static String keyOf(String server, int who) => 'queue|$server|$who';

  /// The queue of a logged-in person is open (the badge in the header shows only then).
  bool get isOpen => _key != null;

  List<QueuedStep> get steps => List.unmodifiable(_steps);
  int get length => _steps.length;
  int get waiting => _steps.where((q) => q.refused == null).length;
  List<QueuedStep> get refused => [for (final q in _steps) if (q.refused != null) q];

  /// How long the oldest step that could be sent has waited (a refused one and those it holds back wait for the
  /// person, not for the network, and must not end the work offline: review v20 A19, v21 A18).
  Duration get age {
    final q = _next;
    return q == null ? Duration.zero : _clock().toUtc().difference(q.step.at);
  }

  bool get full => waiting >= maxSteps || age >= maxAge;
  bool get nearLimit => waiting >= maxSteps * 0.8 || age >= maxAge * 0.8;

  QueuedStep? get _next {
    final held = <String>{};
    for (final q in _steps) {
      if (q.refused != null) {
        held.add(q.doc);
      } else if (!held.contains(q.doc)) {
        return q;
      }
    }
    return null;
  }

  /// A step waits to be sent (not only behind a refused one of its document): a newer step, also of another document,
  /// must not reach the server before it — the stock is shared (review v20 A2).
  bool get hasNext => _next != null;

  /// The step being sent now: the server gets it with the call that tells it how many wait (Z102).
  QueuedStep? _sending;

  /// The step got no answer already: the call that carries it may fail again.
  String? _failed;

  /// The steps the server does not have yet, without the one on the way (unless it failed before), and since when the
  /// oldest of them waits.
  (int, DateTime?) get unsent {
    final left = [
      for (final q in _steps) if (q.refused == null && (q != _sending || q.step.id == _failed)) q.step.at,
    ];
    return (left.length, left.isEmpty ? null : left.reduce((a, b) => a.isBefore(b) ? a : b));
  }

  /// [unsent] of a record of a queue on the device (another person's queue).
  static (int, DateTime?) unsentIn(String? raw) {
    final q = StepQueue(MemoryStore());
    try {
      for (final j in jsonDecode(raw ?? '[]') as List) {
        final s = QueuedStep.fromJson(j);
        if (s != null) q._steps.add(s);
      }
    } catch (_) {
      // a damaged record: its owner is told at the login
    }
    return q.unsent;
  }

  /// The record [older] put before the record [newer] of the same person; null = [older] cannot be read.
  static String? joined(String older, String newer) {
    try {
      final after = jsonDecode(newer) as List, have = {for (final j in after) ((j as Map)['step'] as Map)['id']};
      return jsonEncode([
        for (final j in jsonDecode(older) as List)
          if (!have.contains(((j as Map)['step'] as Map)['id'])) j,
        ...after,
      ]);
    } catch (_) {
      return null;
    }
  }

  /// Something of [doc] still waits or was refused (e.g. a receipt is not closed before its queue is through).
  bool hasDoc(String doc) => _steps.any((q) => q.doc == doc);

  /// The queue of [who] on [server]; another person or server reads its own one.
  Future<void> open(String server, int who) async {
    _retry?.cancel();
    _key = keyOf(server, who);
    _steps.clear();
    waitsForLogin = false;
    _failures = 0;
    _serverErrors.clear();
    broken = false;
    final key = _key!, raw = await store.read(key);
    if (raw != null) {
      try {
        for (final j in jsonDecode(raw) as List) {
          final q = QueuedStep.fromJson(j);
          q == null ? broken = true : _steps.add(q);
        }
      } catch (_) {
        broken = true;
        _steps.addAll(_whole(raw));
      }
      if (broken) {
        await store.write('broken_$key|${_clock().millisecondsSinceEpoch}', raw);
        try {
          await _save(); // put aside once: the next login reads the steps that could be read
        } catch (_) {
          // the damaged record stays and is read again
        }
      }
    }
    notifyListeners();
  }

  /// The steps of a record that was cut: those written whole, up to the damage.
  static List<QueuedStep> _whole(String raw) {
    final out = <QueuedStep>[];
    var depth = 0, start = 0, text = false;
    for (var i = 0; i < raw.length; i++) {
      final c = raw[i];
      if (text) {
        if (c == r'\') {
          i++;
        } else if (c == '"') {
          text = false;
        }
      } else if (c == '"') {
        text = true;
      } else if (c == '{') {
        if (depth++ == 0) start = i;
      } else if (c == '}' && --depth == 0) {
        try {
          final q = QueuedStep.fromJson(jsonDecode(raw.substring(start, i + 1)));
          if (q != null) out.add(q);
        } on FormatException {
          return out;
        }
      }
    }
    return out;
  }

  /// The person logged out: the queue stays on the device for their next login.
  void close() {
    _retry?.cancel();
    _key = null;
    _steps.clear();
    notifyListeners();
  }

  Future<void> _save() async {
    final key = _key;
    if (key == null) return;
    await _write(key, _steps.isEmpty ? null : [for (final q in _steps) q.toJson()]);
  }

  /// Puts the step into the queue (kept on the device before the screen goes on); false = the queue is full, not
  /// open, or the device could not write it (then the step is not in the queue either, review v20 A4) — the screen
  /// sends the step online as before, with the same id.
  Future<bool> add(WorkStep step, String doc, {String? label, Map<String, Object?>? shown}) async {
    if (_key == null || full) return false;
    final q = QueuedStep(step, doc, label: label, shown: shown), saved = Completer<void>();
    q._saving = saved.future;
    _steps.add(q);
    try {
      await _save();
      return true;
    } catch (_) {
      _steps.remove(q);
      return false;
    } finally {
      q._saving = null;
      saved.complete();
      notifyListeners();
    }
  }

  /// Sends what can be sent now; returns when the queue is through, the network is gone or the person logged out.
  /// Without an answer it starts again by itself after a growing pause (1 s … 30 s).
  Future<void> flush(StepSender send) => _flushing ??= _flush(send).whenComplete(() => _flushing = null);

  Future<void> _flush(StepSender send) async {
    _retry?.cancel();
    while (_key != null && _held == 0) {
      final next = _next;
      if (next == null) return;
      if (next._saving != null) {
        await next._saving;
        continue;
      }
      final key = _key;
      _sending = next;
      try {
        final r = await send(next.step);
        if (_key != key) continue; // another person meanwhile: their queue goes on (review v21)
        _steps.remove(next);
        online = true;
        waitsForLogin = false;
        _failures = 0;
        for (final f in [...sentListeners]) {
          f(next, r);
        }
      } on ApiException catch (e) {
        if (_key != key) continue;
        final broke = e.status == 500 && !e.code.startsWith('http_')
            ? _serverErrors.update(next.step.id, (n) => n + 1, ifAbsent: () => 1)
            : 0;
        if (e.isUnanswered && broke < maxServerErrors) {
          online = false;
          _failed = next.step.id;
          _failures++;
          final pause = Duration(seconds: [1, 2, 4, 8, 15, 30][(_failures - 1).clamp(0, 5)]);
          _retry = Timer(pause, () => flush(send));
          notifyListeners();
          return;
        }
        online = true;
        if (e.isLoggedOut) {
          waitsForLogin = true;
          notifyListeners();
          onLoggedOut?.call();
          return;
        }
        next.refused = {'status': e.status, 'code': e.code, 'message': e.message, 'lang': e.lang};
      } finally {
        _sending = null;
      }
      _serverErrors.remove(next.step.id);
      try {
        await _save();
      } catch (_) {
        // the older record stays on the device: after a restart the step goes again with its id, written once
      }
      notifyListeners();
    }
  }

  int _held = 0;

  /// Runs [read] while no step is on the way (review run 256): the step being sent ends first (its request is
  /// bounded), no other one starts. A step written meanwhile would be in the answer of [read] and in the queue at
  /// once. The caller sends the queue again after it.
  Future<T> hold<T>(Future<T> Function() read) async {
    _held++;
    try {
      await _flushing?.catchError((Object _) {}); // its error is the sender's, not the reading's
      return await read();
    } finally {
      _held--;
    }
  }

  /// A refused step is dropped (the person confirmed it; the server keeps its record of the refusal).
  Future<void> discard(QueuedStep q) async {
    _steps.remove(q);
    await _save();
    notifyListeners();
  }

  /// A refused step goes again with corrected data and the same id (the server takes a refused step with new data,
  /// K26); it keeps its place in the order.
  Future<void> resend(QueuedStep q, Map<String, Object?> args) async {
    final i = _steps.indexOf(q);
    if (i < 0) return;
    _steps[i] = QueuedStep(q.step.withArgs(args), q.doc, label: q.label, shown: q.shown);
    await _save();
    notifyListeners();
  }

  @override
  void dispose() {
    _retry?.cancel();
    super.dispose();
  }
}
