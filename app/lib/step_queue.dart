import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';

import 'api.dart';
import 'session.dart' show MemoryStore, Store;
import 'steps.dart';

/// A step in the queue of the device: the step itself (its id and the time of the scan stay), the key of its
/// document and, after the server refused it, why.
class QueuedStep {
  QueuedStep(this.step, this.doc, {this.label, this.shown, this.refused, this.again = false, this.of, this.told = false, Set<String>? repeatedBy, this.inCopy = false})
      : repeatedBy = repeatedBy ?? {};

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

  /// Sent again from "Not through": also a step that needs the server (a move onto a ramp) may be in the queue then, and
  /// the screens read what it changed once it is written.
  final bool again;

  /// The document of the step a [StepQueue.dropCommand] drops (its own [doc] keeps nothing back): its copy on the device
  /// is out of date when the server wrote the step after all (review run 359).
  final String? of;

  /// The person was told something else about its goods than that the office settled the step, so they may have carried
  /// them back (capability review 419). A record of an older app does not say it: it counts as told.
  bool told;

  /// The later steps with which the person entered the same goods again after this one got lost on its way (review v24
  /// A3), and the older one of the same goods once it may be written ([StepQueue._mayCount]); see [StepQueue.isRepeated].
  final Set<String> repeatedBy;

  /// Only said to the listeners ([StepQueue.wroteAway]): the copy of its document on the device has the step, or the
  /// queue holds it, so the copy stays right (capability review 426).
  final bool inCopy;

  /// The step belongs to [d], also one kept apart ('step:…', [StepQueue.keepAside]) that only names its document.
  /// A pick kept before the parts of an order had their own documents ('pick:3') belongs to each of them ('pick:3:B').
  bool isOf(String d) =>
      doc == d || (of == d && step.command != StepQueue.dropCommand) || (doc.startsWith('pick:') && d.startsWith('$doc:'));

  /// In "Not through" without a refusal of the server: it gave no answer to this step, failed on it, or the person set
  /// it aside (review v21 A7). The server has no record of it, so it still counts among the unsent ones.
  bool get isLocal => refused?['local'] == true;

  /// Its record is being written to the device; the queue sends it only after that (review v20 A4).
  Future<void>? _saving;

  Map<String, Object?> toJson() => {'step': step.toJson(), 'doc': doc, if (label != null) 'label': label, if (shown != null) 'shown': shown, if (refused != null) 'refused': refused, if (again) 'again': true, if (of != null) 'of': of, 'told': told, if (repeatedBy.isNotEmpty) 'repeated_by': [...repeatedBy]};

  static QueuedStep? fromJson(Object? j) {
    if (j is! Map || j['doc'] is! String) return null;
    final step = WorkStep.fromJson(j['step']);
    if (step == null) return null;
    final r = j['refused'];
    return QueuedStep(step, j['doc'] as String,
        label: j['label'] is String ? j['label'] as String : null,
        shown: j['shown'] is Map ? Map<String, Object?>.from(j['shown'] as Map) : null,
        refused: r is Map ? Map<String, Object?>.from(r) : null,
        again: j['again'] == true,
        of: j['of'] is String ? j['of'] as String : null,
        told: j['told'] != false,
        repeatedBy: {if (j['repeated_by'] case final List l) for (final id in l) '$id'});
  }
}

typedef StepState = ({bool written, Map<String, dynamic>? result});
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

  /// The ids of the steps the server wrote since the queue was opened: an answer about a step may be older than that
  /// (capability review 475).
  final written = <String>{};

  /// The steps sent again from "Not through" since the queue was opened, by their ids, until the person is told of them
  /// before the same goods go once more (capability review 477, [WorkSteps._sentAgain]).
  final sentAgain = <String, QueuedStep>{};

  Future<void>? _flushing;
  Timer? _retry;
  int _failures = 0;

  /// How many times the server itself failed (500) on a step while it answered: a step it can never process must not
  /// hold the whole queue back for good — after [maxServerErrors] it goes to "Not through" (its id stays).
  static const maxServerErrors = 8;
  final _serverErrors = <String, int>{};

  /// Review v21 A7: from this many attempts without an answer (at the age limit from the first one) the server is asked
  /// whether it has the step. It answers that it has not, [maxSilent] times (at the age limit once): the step goes to
  /// "Not through" and the others go on. Without an answer to the question the network or the server is down: it waits.
  static const askAfter = 6, maxSilent = 3;
  final _tries = <String, int>{}, _silent = <String, int>{};

  /// The answer the server wrote for the step, or written = false (with {status: settled} when the office settled it);
  /// null = no answer to that either.
  Future<StepState?> Function(WorkStep step)? ask;

  /// The step the server does not answer though it answers otherwise: the person may set it aside at once.
  QueuedStep? get stuck {
    final q = _next;
    return q != null && _silent.containsKey(q.step.id) ? q : null;
  }

  void _forget(String id) {
    _serverErrors.remove(id);
    _tries.remove(id);
    _silent.remove(id);
  }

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
      for (final q in _steps)
        if (q.isLocal || (q.refused == null && (q != _sending || q.step.id == _failed))) q.step.at,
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
    _tries.clear();
    _silent.clear();
    written.clear();
    sentAgain.clear();
    broken = false;
    final key = _key!, raw = await store.read(key);
    _untold = await store.read('untold|$key') != null;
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
        try {
          await store.write('broken_$key|${_clock().millisecondsSinceEpoch}', raw);
          await _save(); // put aside once: the next login reads the steps that could be read
        } catch (_) {
          // the damaged record stays and is read again
        }
      }
      if (!_untold) {
        for (final q in _steps) {
          if (q.refused != null) q.told = true;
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

  /// [_save] after a change the older record on the device can stand in for: when it cannot be written (a full device),
  /// a step sent goes again after a restart with its id, written once, and one dropped is in "Not through" again.
  Future<bool> _keep() async {
    try {
      await _save();
    } catch (_) {
      return false; // the queue in the memory goes on; the next change writes it again
    }
    if (!_untold && _steps.any((q) => q.refused != null && !q.told)) await _markUntold(true);
    return true;
  }

  /// "told = false" of the record on the device holds only with this mark beside it: a full device cannot write that the
  /// person was told, but it can still delete the mark (review v24 A12).
  bool _untold = false;

  Future<void> _markUntold(bool on) async {
    final key = _key;
    if (key == null) return;
    try {
      await store.write('untold|$key', on ? '1' : null);
      _untold = on;
    } catch (_) {
      // without the mark the steps count as told: the office may look at one more than it has to
    }
  }

  /// Puts the step into the queue (kept on the device before the screen goes on); false = the queue is full, not
  /// open, or the device could not write it (then the step is not in the queue either, review v20 A4) — the screen
  /// sends the step online as before, with the same id. [repeats]: the older steps whose goods it enters again ([repeat]).
  Future<bool> add(WorkStep step, String doc, {String? label, Map<String, Object?>? shown, Set<String> repeats = const {}}) async {
    if (_key == null) return false;
    // set aside from another screen while its answer was on the way: it waits in "Not through" already
    if (_steps.any((q) => q.step.id == step.id && q.isLocal)) return true;
    if (full) return false;
    final q = QueuedStep(step, doc, label: label, shown: shown), saved = Completer<void>();
    q._saving = saved.future;
    _steps.add(q);
    for (final x in _steps) {
      if (repeats.contains(x.step.id)) x.repeatedBy.add(step.id);
    }
    try {
      await _save();
      return true;
    } catch (_) {
      _steps.remove(q);
      for (final x in _steps) {
        x.repeatedBy.remove(step.id);
      }
      return false;
    } finally {
      q._saving = null;
      saved.complete();
      notifyListeners();
    }
  }

  /// Sends what can be sent now; returns when the queue is through, the network is gone or the person logged out.
  /// Without an answer it starts again by itself after a growing pause (1 s … 30 s).
  /// While a reading holds the queue ([hold]) nothing starts and the next try stays planned: of two readings the first to
  /// end cancelled it, the second joined that sending already over, and the step waited for good (gate seed 768403).
  Future<void> flush(StepSender send) => _flushing == null && _held > 0
      ? Future.value()
      : _flushing ??= _flush(send).whenComplete(() => _flushing = null);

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
        _through(next, r);
      } on ApiException catch (e) {
        if (_key != key) continue;
        final broke = e.status == 500 && !e.code.startsWith('http_')
            ? _serverErrors.update(next.step.id, (n) => n + 1, ifAbsent: () => 1)
            : 0;
        var silent = false;
        if (e.isUnanswered && broke < maxServerErrors) {
          final id = next.step.id;
          _failed = id;
          final state = await _ask(next.step), result = state?.result;
          if (_key != key) continue;
          if (result != null && state!.written) {
            _through(next, result); // the answer that kept getting lost: a count may have to be done again
          } else if (state?.written == false) {
            silent = _silent.update(id, (n) => n + 1, ifAbsent: () => 1) >= maxSilent || age >= maxAge;
          }
          if (next.refused != null) { // set aside by the person meanwhile
            _failures = 0;
            continue;
          }
        }
        if (!_steps.contains(next)) {
          // through: saved below
        } else if (e.isUnanswered && broke < maxServerErrors && !silent) {
          online = false;
          _failures++;
          final pause = Duration(seconds: [1, 2, 4, 8, 15, 30][(_failures - 1).clamp(0, 5)]);
          _retry = Timer(pause, () => flush(send));
          notifyListeners();
          return;
        } else {
          online = true;
          if (e.isLoggedOut) {
            waitsForLogin = true;
            notifyListeners();
            onLoggedOut?.call();
            return;
          }
          _failures = 0;
          final drop = next.step.command == dropCommand;
          if (drop && e.code == 'not_found') {
            _steps.remove(next); // a server that does not know it (older): the person has decided, nothing more to do
          } else {
            next.refused = {
              'status': e.status,
              'code': silent ? 'no_answer' : e.code,
              'message': e.message,
              'lang': e.lang,
              if (e.isUnanswered || drop) 'local': true, // the office does not know of the drop yet: it goes again
            };
          }
        }
      } finally {
        _sending = null;
      }
      _forget(next.step.id);
      await _keep();
      notifyListeners();
    }
  }

  /// The server wrote a step sent directly (or it went into the queue) whose screen was left meanwhile: a screen open on
  /// its goods reads them again, and set aside before its answer came it waits no more (review v23 A2).
  void wroteAway(WorkStep step, Map<String, dynamic> result, {String? of, String? label, bool inCopy = false}) {
    final n = _steps.length;
    if (result['queued'] != true) {
      written.add(step.id);
      _steps.where((q) => q.step.id == step.id).forEach(_mayCount);
      _steps.removeWhere((q) => q.step.id == step.id);
    }
    if (_steps.length != n) {
      unawaited(_keep());
      notifyListeners();
    }
    for (final f in [...sentListeners]) {
      f(QueuedStep(step, 'step:${step.id}', label: label, of: of, inCopy: inCopy), result);
    }
  }

  /// The server has the step.
  void _through(QueuedStep q, Map<String, dynamic> result) {
    _steps.remove(q);
    written.add(q.step.id);
    if (q.step.command == dropCommand && result['status'] == 'written') written.add('${q.step.args['dropped_step']}');
    _mayCount(q);
    q.refused = null; // set aside by the person while it was on the way: written, not in "Not through" (receive monkey, seed 33373)
    online = true;
    waitsForLogin = false;
    _failures = 0;
    // only now it is known that the dropped step entered nothing again (capability review 471)
    if (q.step.command == dropCommand && result['status'] == 'dropped') notRepeated('${q.step.args['dropped_step']}');
    for (final f in [...sentListeners]) {
      f(q, result);
    }
  }

  Future<StepState?> _ask(WorkStep step) async {
    final tries = _tries.update(step.id, (n) => n + 1, ifAbsent: () => 1);
    return tries >= askAfter || age >= maxAge ? await ask?.call(step) : null;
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

  /// The server takes `told_settled` of a drop; an older one refuses an unknown field.
  bool tellsSettled = false;

  /// The person is being told what to do with the goods of [q]: kept unless it is that the office settled it.
  Future<void> tell(QueuedStep q) async {
    if (q.told || q.refused?['code'] == 'step_settled' || !_steps.contains(q)) return;
    q.told = true;
    if (!await _keep() && _untold) await _markUntold(false);
  }

  /// Tells the server that a step was dropped (Z108, review v21 A10).
  static const dropCommand = 'drop_refused_step';

  /// A refused step is dropped (the person confirmed it). The server is told in its place in the order: it never writes
  /// the step and the office does not book it by hand as one still missing.
  Future<void> discard(QueuedStep q) async {
    final i = _steps.indexOf(q);
    if (i < 0) return;
    _forget(q.step.id);
    q.refused != null && !q.isLocal && notWritten(q.refused?['code']) ? notRepeated(q.step.id) : _mayCount(q);
    final s = q.step;
    _steps[i] = QueuedStep(
        WorkStep(dropCommand, {
          'dropped_step': s.id,
          'dropped_command': s.command,
          'dropped_time': s.at.toIso8601String(),
          'dropped_args': {
            'item_id': ?s.item,
            ..._goods(s.args),
            for (final e in s.args.entries)
              if (e.key == 'issue_lines' || e.key == 'receipt_lines')
                e.key: [for (final l in e.value as List) _goods((l as Map).cast<String, Object?>())],
          },
          // nobody took the goods back: the step the office settled is not its work again (capability review 419)
          if (tellsSettled && !q.told && q.refused?['code'] == 'step_settled') 'told_settled': true,
        }),
        'drop:${s.id}',
        label: q.label,
        shown: {'code': q.refused?['code']}, // what the person is told about the goods while the server does not know it
        of: q.doc);
    await _keep();
    notifyListeners();
  }

  /// What the arguments of a step (or of one of its lines) say of the goods.
  static Map<String, Object?> _goods(Map<String, Object?> args) => {
        for (final e in args.entries)
          if ((e.key.endsWith('_id') && e.value is int) || ((e.key == 'qty' || e.key == 'tag_code') && e.value != null))
            e.key: e.value is int ? e.value : '${e.value}',
      };

  /// A refused step goes again with corrected data and the same id (the server takes a refused step with new data,
  /// K26); it keeps its place in the order.
  Future<void> resend(QueuedStep q, Map<String, Object?> args) async {
    _renew(q, args);
    await _keep();
    notifyListeners();
  }

  void _renew(QueuedStep q, Map<String, Object?> args) {
    final i = _steps.indexOf(q);
    if (i < 0) return;
    _forget(q.step.id);
    _mayCount(q);
    sentAgain[q.step.id] = _steps[i] =
        QueuedStep(q.step.withArgs(args), q.doc, label: q.label, shown: q.shown, again: true, of: q.of, told: q.told, repeatedBy: q.repeatedBy);
  }

  /// The goods of the steps [ids] are being entered again with the step [by].
  void repeat(Set<String> ids, String by) {
    var changed = false;
    for (final q in _steps) {
      if (ids.contains(q.step.id) && q.repeatedBy.add(by)) changed = true;
    }
    if (!changed) return;
    unawaited(_keep());
    notifyListeners();
  }

  /// [q] is sent again, written or its fate is not known: the steps with which its goods were entered again would write
  /// them twice now (capability review 473). The caller saves the queue.
  void _mayCount(QueuedStep q) {
    for (final x in _steps) {
      if (q.repeatedBy.contains(x.step.id)) x.repeatedBy.add(q.step.id);
    }
  }

  /// The step [by] is refused and gone for good: it entered nothing again.
  void notRepeated(String by) {
    var changed = false;
    for (final q in _steps) {
      if (q.repeatedBy.remove(by)) changed = true;
    }
    if (!changed) return;
    unawaited(_keep());
    notifyListeners();
  }

  /// A refusal with [code] says that the goods of the step are not written: not one the office booked by hand, nor one
  /// the server has with other data.
  static bool notWritten(Object? code) => code != 'step_settled' && code != 'step_conflict';

  /// The goods of [q] were entered again: sent again it would write them twice, so "Not through" asks to look at the
  /// document first. Not while the server refuses the later step (capability review 470): sent again from "Not through"
  /// and written, it counts.
  bool isRepeated(QueuedStep q) => q.repeatedBy
      .any((id) => !_steps.any((x) => x.step.id == id && x.refused != null && !x.isLocal && notWritten(x.refused?['code'])));

  /// The server keeps refusing that a step was dropped (the person lost the right, review v24 A19): its first refusal is
  /// not the last one, the person may leave it to the office. The step itself was never written.
  static bool canHandOver(QueuedStep q) =>
      q.step.command == dropCommand && q.again && switch (q.refused?['status']) { final int s => s >= 400 && s < 500, _ => false };

  Future<void> handOver(QueuedStep q) async {
    if (!canHandOver(q) || !_steps.remove(q)) return;
    _forget(q.step.id);
    await _keep();
    notifyListeners();
  }

  /// Refused steps go again as they are, in their order and with their ids (review v21 A9): the server was repaired, or
  /// the office removed the cause of the refusal.
  Future<void> again(Iterable<QueuedStep> refused) async {
    for (final q in [...refused]) {
      _renew(q, q.step.args);
    }
    await _keep();
    notifyListeners();
  }

  /// A step kept apart (sent again from the home screen or after a login) that the server refused: the screen with its
  /// lines is closed, so it waits in "Not through" as the steps of the queue do. Only a step with goods, also a whole
  /// tag moved (review run 350): a move of stock in the document the queue gives it, so a later one does not overtake it.
  /// false = the device could not write it (review run 355): the caller keeps the record of the step.
  Future<bool> keepRefused(WorkStep step, ApiException e, {String? label, String? of}) =>
      _keepApart(step, label, of, {'status': e.status, 'code': e.code, 'message': e.message, 'lang': e.lang});

  /// A step kept apart the person goes on without: as [setAside] (review run 353).
  Future<bool> keepAside(WorkStep step, {String? label, String? of}) => _keepApart(step, label, of, {'code': 'set_aside', 'local': true});

  Future<bool> _keepApart(WorkStep step, String? label, String? of, Map<String, Object?> refused) async {
    if (!step.hasGoods) return true;
    final there = _steps.where((q) => q.step.id == step.id).firstOrNull;
    if (there != null) {
      if (there.isLocal && refused['local'] != true) { // set aside before the refusal came: now it is known why
        there.refused = refused;
        await _keep();
        notifyListeners();
      }
      return true;
    }
    if (_key == null) return false;
    final doc = switch (step.command) {
      'tag_move' => 'tag:${step.args['tag_code']}',
      'putaway' => 'stock:${step.args['stock_id']}', // sent again, its goods go from the lists of stock (seed 777884)
      _ => 'step:${step.id}',
    };
    final q = QueuedStep(step, doc, label: label, refused: refused, of: of, told: true); // its screen said something already
    _steps.add(q);
    try {
      await _save();
      return true;
    } catch (_) {
      _steps.remove(q);
      return false;
    } finally {
      notifyListeners();
    }
  }

  /// The steps of "Not through" the office may have settled since (a dropped one under its first id).
  Map<String, QueuedStep> get _open => {
        for (final q in refused)
          if (q.step.command == dropCommand) ...{
            if (q.shown?['code'] != 'step_settled') '${q.step.args['dropped_step']}': q,
          } else if (q.refused?['code'] != 'step_settled')
            q.step.id: q,
      };
  List<String> get maybeSettled => [..._open.keys];

  /// The office settled these steps after the server refused them (capability review 415): they are kept as if the
  /// server had just answered so, the reason of the refusal stays.
  Future<void> officeSettled(Set<String> ids) async {
    final found = [for (final e in _open.entries) if (ids.contains(e.key)) e.value];
    if (found.isEmpty) return;
    for (final q in found) {
      if (q.step.command == dropCommand) {
        _steps[_steps.indexOf(q)] = QueuedStep(q.step, q.doc,
            label: q.label, shown: {...?q.shown, 'code': 'step_settled'}, refused: q.refused, again: q.again, of: q.of, told: q.told);
      } else {
        q.refused = {...?q.refused, 'status': 409, 'code': 'step_settled'}..remove('local');
        _mayCount(q);
      }
    }
    await _keep();
    notifyListeners();
  }

  /// The person sets aside a step the server does not answer: it waits in "Not through", the other documents go on.
  Future<void> setAside(QueuedStep q) async {
    if (q.refused != null || !_steps.contains(q)) return;
    q.refused = {'code': 'set_aside', 'local': true};
    _forget(q.step.id);
    _failures = 0;
    await _keep();
    notifyListeners();
  }

  @override
  void dispose() {
    _retry?.cancel();
    super.dispose();
  }
}
