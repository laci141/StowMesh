import 'dart:async';

import 'package:flutter/material.dart';

import '../api.dart';
import '../app_scope.dart';
import '../code_kind.dart';
import '../kept_docs.dart';
import '../scan.dart';
import '../session.dart';
import '../sound.dart';
import '../step_queue.dart';
import '../steps.dart';
import '../strings.dart';
import '../theme/stow_theme.dart';
import '../ui_log.dart';
import 'scan_bar.dart';
export '../tag_shape.dart';

/// What a work screen tells the list it goes back to when it is not a green "done": the work is gone meanwhile
/// (a round finished, a receipt closed) and the list says so in orange.
class GoneMeanwhile {
  const GoneMeanwhile(this.text);

  final String text;
}

/// Common part of the work screens: busy state, error/info banner, sending a step with "Retry" after a lost
/// answer (same step id, so the server writes it once), yes/no questions.
mixin WorkSteps<W extends StatefulWidget> on State<W> {
  /// Work on the way (a load, a lookup, a step): `busy = true` starts one, `busy = false` ends one, and the screen
  /// is busy until the last one ends. With a plain flag the first to end unblocked the screen while another still
  /// waited, and its late answer switched the item under a quantity typed meanwhile (gate seed 883029, 16.12.2026).
  int _busyCount = 0;
  bool get busy => _busyCount > 0;
  set busy(bool on) => _busyCount = on ? _busyCount + 1 : (_busyCount > 0 ? _busyCount - 1 : 0);

  /// Starts a load (also from didChangeDependencies, where the build follows anyway): the screen is busy at once.
  /// With only the flag, "Retry" of a failed load left the screen looking idle — a second Retry loaded twice and
  /// "waiting for the server" came late (gate seed 211720).
  void startBusy() => setState(() => busy = true);
  String? error;
  String? info;
  bool infoWarn = false; // the info is a warning (orange), not a success
  WorkStep? pending; // step without an answer (network) — "Retry" sends it again with the same id

  T get t => App.of(context).t;

  /// Disabled buttons while a step is on the way or waits for "Retry".
  bool get blocked => busy || pending != null;

  /// Counts what was done while the screen could not take it; [WorkScaffold] shows why at once.
  final busyInputs = ValueNotifier<int>(0);
  String? lastBusyInput; // 'tap', 'scan' or 'key'
  DateTime _buzzed = DateTime.fromMillisecondsSinceEpoch(0);

  /// A tap, scan or key while a step is on the way (or waits for "Retry"): it is not taken, but it must not vanish
  /// without a sign — the person would think the reader froze and press again and again (pilot 12.12.2026).
  void busyInput(String what, [String? code]) {
    uiLog.add('msg', {'level': 'busy_input', 'what': what, 'code': code, 'busy': busy, 'pending': pending != null});
    final now = DateTime.now();
    if (now.difference(_buzzed) > const Duration(milliseconds: 600)) {
      _buzzed = now;
      Sounds.buzz();
    }
    lastBusyInput = what;
    busyInputs.value++;
  }

  Session? _session; // of the last step
  UnsentStep? _behind; // [pending] not sent: an older step without an answer could not be set aside (review run 357)

  /// Leaving with a step without an answer keeps it (AI review v19 S6): it may have been written, so the home screen
  /// offers to check it and send it again with its own id.
  @override
  void dispose() {
    final s = _session;
    if (s != null && pending != null) {
      if (_behind?.step.id == pending!.id) {
        s.leftBehind(_behind!);
      } else if (s.stage == Stage.loggedIn && s.unsent?.step == pending) {
        s.keptOnLeave();
      }
    }
    if (_onQueue != null) _watched?.removeListener(_onQueue!);
    _watched?.sentListeners.remove(_onSent);
    _keptRetry?.cancel();
    _replacedPause?.cancel();
    busyInputs.dispose();
    super.dispose();
  }

  final _keypadWrote = Expando<String>(); // what the keypad last wrote into a quantity field

  /// The device keypad at a quantity step, without tapping the field: digits type the quantity (the first one
  /// replaces a suggested quantity), backspace deletes, Enter confirms. Every work screen with a quantity uses it —
  /// the pilot of 11.12. found the reader "stuck at the quantity" on picking, review v16 (A2) on the others.
  void qtyKey(PadKey key, TextEditingController qty, Future<void> Function() confirm) {
    switch (key.kind) {
      case PadKind.char when key.isDigit:
        final typed = _keypadWrote[qty] == qty.text;
        qty.text = (typed ? qty.text : '') + key.char!.replaceAll(',', '.');
        _keypadWrote[qty] = qty.text;
      case PadKind.backspace:
        final s = qty.text;
        qty.text = s.isEmpty ? '' : s.substring(0, s.length - 1);
        _keypadWrote[qty] = qty.text;
      case PadKind.enter:
        confirm();
      default:
        break;
    }
  }

  /// A suggested quantity: the next digit from the keypad replaces it.
  void suggestQty(TextEditingController qty, String text) {
    qty.text = text;
    _keypadWrote[qty] = null;
  }

  Timer? _replacedPause;
  String? _replacedBy;

  /// The server refused the quantity and [qty] now offers another one: a press of Confirm on its way still meant the old
  /// one ([pressMeantOld]).
  void qtyReplaced(TextEditingController qty) {
    _replacedBy = qty.text;
    _replacedPause?.cancel();
    _replacedPause = Timer(const Duration(seconds: 1), () {});
  }

  /// The other quantity is offered since a moment ([qtyReplaced]): the person has not read why yet.
  bool get justReplaced => _replacedPause?.isActive ?? false;

  /// Confirm pressed again and again on slow Wi-Fi: the presses after the refusal would write the offered quantity the
  /// person has not read (picker seed 768457, review run 394). It is taken after a pause without a press, or at once
  /// when the person typed another quantity.
  bool pressMeantOld(TextEditingController qty) {
    if (!justReplaced || qty.text != _replacedBy) return false;
    qtyReplaced(qty);
    uiLog.add('msg', {'level': 'busy_input', 'what': 'early'});
    Sounds.cue(Cue.error);
    return true;
  }

  void fail(Object e) {
    Sounds.cue(Cue.error);
    if (mounted) {
      setState(() {
        error = errorText(t, e);
        info = null;
      });
    }
  }

  /// The step went through (green); [cue] = Cue.done when it was the last one of the document; [logged] replaces
  /// [text] in the record of the controls when the text holds a secret (a new PIN).
  void ok([String? text, Cue cue = Cue.ok, String? logged]) {
    Sounds.cue(cue);
    if (text != null) uiLog.message('ok', logged ?? text);
    setState(() {
      error = null;
      info = text;
      infoWarn = false;
    });
  }

  /// The step went through, but the person should notice something (orange).
  void warn(String text) {
    Sounds.buzz();
    uiLog.message('warn', text);
    setState(() {
      error = null;
      info = text;
      infoWarn = true;
    });
  }

  Future<void> guard(Future<void> Function() work) async {
    setState(() => busy = true);
    try {
      await work();
    } catch (e) {
      fail(e);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  /// What the screen shows is from before a step written since ([refusalUnread]) and its reading was lost: the goods
  /// it offers may be done already. A new step waits for the reading, "Retry" of one sent before does not.
  bool _notRead(WorkStep step) {
    heldBack = null; // of a step before
    if (!refusalUnread || fromKept != null || step.goodsKey == null || pending?.id == step.id) return false;
    fail(t('err.network'));
    return true;
  }

  /// What the person was told when their step was not sent, because an older one already did it ([_doneBefore]).
  String? heldBack;

  /// The older steps with the goods of the step being sent that never came to the server ([StepQueue.repeat]), by their
  /// ids, with what the person is told of them.
  Map<String, String> _lost = const {};

  /// The person left a screen before the answer to its step and does the same goods of [of] again (capability review
  /// 425): what the screen shows may be from before that step. So the server is asked about it first. Written, still on
  /// the way or not known = true: [step] is not sent and the person is told; not written = it goes as before. One the
  /// office settled by hand (review v24 A7) = true once: it then waits in "Not through" and asks nothing more.
  Future<bool> _doneBefore(Session session, WorkStep step, String of) async {
    _lost = {};
    final goods = step.goodsKey, queue = session.queue, ask = queue.ask;
    // a step that is a document of its own (an issue, a receipt without a document, new goods): the older one of the same
    // command with any of its goods may be this work entered again
    final own = of.endsWith(':${step.id}') ? step.ownGoods : const <String>{};
    if ((goods == null && own.isEmpty) || ask == null || session.unsent?.step.id == step.id) return false; // sent already: only its id goes again
    // [d]: its document, null from an app that did not name it
    bool again(WorkStep s, String? d) =>
        own.isNotEmpty && s.command == step.command && s.id != step.id && (d == null || d.endsWith(':${s.id}')) && s.ownGoods.any(own.contains);
    bool same(WorkStep s) => s.id != step.id && goods != null && s.goodsKey == goods && !isRead(s);
    if (_sentAgain(queue, (q) => again(q.step, q.of ?? q.doc) || (_uncounted.contains(q.step.command) && q.isOf(of) && same(q.step)))) return true;
    final older = [
      if (session.unsent case final u? when (u.of == of && same(u.step)) || again(u.step, u.of)) (step: u.step, label: u.label),
      for (final q in queue.steps)
        if (q.isLocal && ((q.isOf(of) && same(q.step)) || again(q.step, q.of ?? q.doc))) (step: q.step, label: q.label),
    ];
    for (final o in older) {
      final state = session.onTheWay.contains(o.step.id) ? null : await ask(o.step);
      if (!mounted) return true; // kept since the screen was left
      final settled = state?.written == false && state?.result != null;
      final label = (o.label ?? o.step.command).split('\n').first;
      if (state?.written == false && !settled) {
        _lost[o.step.id] = label;
        continue;
      }
      pending = null;
      _behind = null;
      if (settled) {
        fail(heldBack = '$label: ${t('offline.act_settled')}');
        if (session.unsent?.step.id == o.step.id) {
          await queue.keepRefused(o.step, ApiException(409, 'step_settled', t('err.step_settled')), label: o.label, of: of);
          session.settled(o.step);
        } else {
          await queue.officeSettled({o.step.id});
        }
      } else if (state == null) {
        fail(heldBack = t('offline.older_first', {'label': label}));
      } else {
        session.settled(o.step);
        fail(heldBack = t('offline.older_written', {'label': label}));
        queue.wroteAway(o.step, state.result ?? const {}, of: of, label: o.label); // this screen reads what is left, too
      }
      return true;
    }
    return false;
  }

  /// Goods no screen adds to what it shows while their step waits, and none lets go once it is written ([_doneUnder]).
  static const _uncounted = {'lend', 'return_loan', 'lose_loan', 'receive_unexpected'};

  /// An older step with the same goods ([sameGoods]) was sent again from "Not through" (capability review 477): it is no
  /// longer among the ones the server is asked about, and what the person has typed may be its work. Waiting in the
  /// queue it holds the new step back, written it does so once: the person reads it and then does more on purpose.
  bool _sentAgain(StepQueue queue, bool Function(QueuedStep q) sameGoods) {
    for (final q in [...queue.sentAgain.values, for (final q in queue.steps) if (q.again) q]) { // the second ones: from before a restart
      final id = q.step.id, written = queue.written.contains(id);
      if (!sameGoods(q) || (!written && !queue.steps.any((x) => x.step.id == id && x.refused == null))) continue;
      if (written) queue.sentAgain.remove(id);
      pending = null;
      _behind = null;
      fail(heldBack = t(written ? 'offline.older_written' : 'offline.older_first', {'label': (q.label ?? q.step.command).split('\n').first}));
      return true;
    }
    return false;
  }

  /// The server said that the steps [_lost] are not written, but one of them was sent again from "Not through" before that
  /// answer came (capability review 475): the new step is not sent, as in [_doneBefore]. Asked right before the new step
  /// is kept or queued with its link to them; from then on [Session.laterAside] and their cards know of it. One refused by
  /// the server or dropped meanwhile does not hold it.
  bool _sentSince(Session session) {
    final queue = session.queue;
    for (final MapEntry(key: id, value: label) in _lost.entries) {
      final q = queue.steps.where((q) => q.step.id == id).firstOrNull, code = q?.refused?['code'];
      final String why;
      if (queue.written.contains(id) || code == 'step_conflict') {
        why = t('offline.older_written', {'label': label});
      } else if (code == 'step_settled') {
        why = '$label: ${t('offline.act_settled')}';
      } else if ((q != null && q.refused == null) || session.onTheWay.contains(id)) {
        why = t('offline.older_first', {'label': label});
      } else {
        continue;
      }
      pending = null;
      _behind = null;
      fail(heldBack = why);
      return true;
    }
    return false;
  }

  /// The goods chosen on the screen now, as [WorkStep.goodsKey] of the step they would become; null = none, or the
  /// screen looks after them itself.
  String? get chosenGoods => null;

  /// Nothing is chosen any more, the goods are scanned again.
  void letGo() {}

  /// The draft with the lines of the step on the way, kept again when the server refuses it ([Session.settled]).
  (String, Map<String, Object?>)? get linesBack => null;

  /// The step [q] of a screen left before its answer is written (or waits in the queue) while the same goods are chosen
  /// here: the quantity was meant for what the screen said before that (away simulator, seed 191808). So they are let go
  /// with a word and chosen again from what the screen says now. A step on its way from here was asked about already
  /// ([_doneBefore]). One sent again from "Not through" waits in the queue first (capability review 477): the goods are
  /// let go then, and once it is written the word says so.
  void _doneUnder(QueuedStep q, Map<String, dynamic> r) {
    if (!mounted) return; // left while its document was read again (putaway simulator, seed 653585)
    final waits = r['queued'] == true;
    final why = t(waits ? 'offline.older_first' : 'offline.older_written', {'label': (q.label ?? q.step.command).split('\n').first});
    if (!waits && _letGoFor == q.step.id && error != null && error == heldBack) setState(() => error = heldBack = why);
    final chosen = pending == null ? chosenGoods : null;
    if (chosen == null) return;
    final dropped = q.step.command == StepQueue.dropCommand ? q.step.args['dropped_args'] : null;
    if (chosen != (dropped is Map ? WorkStep.goodsOf(dropped.cast<String, Object?>()) : q.step.goodsKey)) return;
    setState(letGo);
    _letGoFor = q.step.id;
    fail(heldBack = why);
  }

  String? _letGoFor; // the step of the last [_doneUnder]

  /// "Retry" of a step the queue has since the older one with its goods was sent again ([Session.laterAside]): set aside,
  /// refused there too or waiting behind it (capability review 474). It goes only from there, its card says what to do.
  bool _setAside(Session session, WorkStep step) {
    final queue = session.queue, steps = queue.steps, q = steps.where((q) => q.step.id == step.id).firstOrNull;
    if (q == null) return false;
    pending = null;
    _behind = null;
    final written = queue.isRepeated(q) && !steps.any((x) => q.repeatedBy.contains(x.step.id));
    final why = written
        ? 'offline.older_written'
        : q.isLocal
            ? 'offline.older_first'
            : q.refused == null && queue.hasNext
                ? 'offline.queue_first'
                : 'offline.refused_here';
    fail(heldBack = t(why, {'label': (q.label ?? step.command).split('\n').first, 'n': queue.waiting}));
    return true;
  }

  /// Sends a step and returns the answer; null when it failed (the error is shown, a step without an answer
  /// stays pending for "Retry").
  /// A step without an answer survives a logout meanwhile ([Session.unsent], review v16 A6).
  /// [doc]: the step may go into the queue of the device when its answer is lost ([runQueued]).
  /// [of]: its document, when it needs the server ([runAfterQueue]).
  Future<Map<String, dynamic>?> run(WorkStep step, {String? doc, String? label, Map<String, Object?>? shown, String? of}) async {
    if (_notRead(step) || _setAside(App.of(context).session, step)) return null;
    pending = step;
    final session = _session = App.of(context).session;
    final mine = UnsentStep(step, session.user?.id, label, doc ?? of);
    heldBack = null;
    if (doc ?? of case final d?) {
      _behind = mine;
      if (await _doneBefore(session, step, d) || !mounted) return null;
      _behind = null;
    } else {
      _lost = {}; // of the step before
    }
    for (var left = session.unsent; left != null && left.step.id != step.id; left = session.unsent) {
      _behind = mine; // left on another screen: this step takes its place only once it is kept
      if (!await session.setUnsentAside()) {
        if (mounted) fail(t('offline.older_first', {'label': (left.label ?? left.step.command).split('\n').first}));
        return null; // "Retry" tries it again
      }
      if (!mounted) return null; // the session has it since the screen was left
    }
    if (_sentSince(session)) return null;
    _behind = null;
    session.unsent = mine;
    session.queue.repeat({..._lost.keys}, step.id);
    if (session.queue.hasNext) {
      // one order for all steps (review v20 A2): what the person did before goes to the server before this step
      await session.flushQueue().timeout(const Duration(seconds: 5), onTimeout: () {});
      if (!mounted || _setAside(session, step)) return null; // the older one was sent from "Not through" meanwhile
      if (session.queue.hasNext) {
        fail(t('offline.queue_first', {'n': session.queue.waiting}));
        return null; // "Retry" sends it with the same id
      }
    }
    try {
      final r = await withSession(context, (s) => runStep(s, step));
      pending = null;
      session.settled(step);
      error = null; // e.g. the network error before "Retry"
      _keptWritten(session, step, doc, label, shown);
      if (!mounted) session.queue.wroteAway(step, r, of: doc ?? of, label: label, inCopy: doc != null);
      return r;
    } on ApiException catch (e) {
      if (doc != null && e.isUnanswered && await session.queue.add(step, doc, label: label, shown: shown)) {
        // it keeps its own id in the queue, which sends it again when the network is back
        pending = null;
        session.settled(step);
        error = null;
        session.queue.online = false;
        if (!mounted) session.queue.wroteAway(step, queued, of: doc, label: label, inCopy: true);
        unawaited(session.flushQueue());
        return queued;
      }
      if (!e.isUnanswered) {
        pending = null;
        if (e.status != 401) { // refused; 401 = logged out, the step waits for the login
          // its screen was left: nobody reads the refusal there, the goods in hand wait in "Not through"
          if (mounted && StepQueue.notWritten(e.code)) session.queue.notRepeated(step.id); // these goods were not written a second time
          if (mounted) {
            session.settled(step, back: linesBack);
          } else if (await session.queue.keepRefused(step, e, label: label, of: doc ?? of)) {
            session.settled(step);
          }
        }
      } else if (_keptDoc != null) {
        // written or not, nobody knows: the copy kept on the device no longer tells the totals (receive monkey)
        unawaited(session.kept.drop(_keptDoc!));
      }
      // written or not: a screen open on its goods reads them again (capability review 425)
      if (e.isUnanswered && !mounted) session.queue.wroteAway(step, queued, of: doc ?? of, label: label);
      fail(e);
      if (mounted) await onRejected(e);
      return null;
    }
  }

  /// B2 offline (design 20, chapter 4): a step whose result the screen foretells from the data of the task. Without
  /// network — or behind any step still waiting in the queue, a refused one of its document too — it goes into the queue of the person and the
  /// screen goes on at once ([queued] answer); with network it goes as [run], and when its answer is lost it moves into
  /// the queue with its own id instead of waiting for "Retry". A full queue (or a server without one) = [run].
  Future<Map<String, dynamic>?> runQueued(WorkStep step, String doc, {String? label, Map<String, Object?>? shown}) async {
    if (_notRead(step) || _setAside(App.of(context).session, step)) return null;
    final session = App.of(context).session, queue = session.queue;
    if (!queue.online || queue.hasNext || queue.hasDoc(doc)) {
      // the copy on the device does not hold a step still on the way from a screen left (capability review 426)
      final before = pending;
      pending = step; // left while the server is asked, it is kept as in [run]
      _session = session;
      _behind = UnsentStep(step, session.user?.id, label, doc);
      heldBack = null;
      if (await _doneBefore(session, step, doc) || !mounted) return null;
      // the older one is still kept outside the queue (started without network): there it would be offered again
      // without a word about these goods (capability review 462)
      if (session.unsent case final u? when _lost.containsKey(u.step.id)) {
        if (!await session.setUnsentAside()) {
          if (mounted) fail(t('offline.older_first', {'label': (u.label ?? u.step.command).split('\n').first}));
          return null; // "Retry" tries it again
        }
        if (!mounted) return null; // the session has it since the screen was left
      }
      if (_sentSince(session)) return null;
      pending = before;
      _behind = null;
      if (await queue.add(step, doc, label: label, shown: shown, repeats: {..._lost.keys})) {
        unawaited(session.stepsKept([step.id]));
        queue.repeat({..._lost.keys}, step.id); // also when the queue had it already
        if (pending == step) {
          pending = null; // "Retry" of a step that went into the queue meanwhile
          session.settled(step);
        }
        error = null;
        unawaited(session.flushQueue());
        return queued;
      }
    }
    if (!mounted) return null;
    return run(step, doc: doc, label: label, shown: shown);
  }

  /// Loads a document ([load]) so that the screen can add what still waits in the queue ([waitingOf]) without
  /// counting a step twice. Review run 254: the steps of [doc] go first (a few seconds at most). Review run 256: a
  /// step may be written though its answer has not come (slow or lost) — the document loads while the queue sends
  /// nothing, and the server says which of the waiting steps it has written: they are in its totals already. [doc]
  /// null = every document of the queue (a list the moves of any document change). A request the device stopped waiting
  /// for may still come to the server between the question and the document: asked once more after it, and what was
  /// written meanwhile loads the document again (receive monkey with outages, seed 561989: 6 pieces shown as 12).
  /// The steps in "Not through" are asked about too: one set aside may be written late, and sent again from there it
  /// would be added to a document that holds it already (review run 361).
  Future<R> settled<R>(String? doc, Future<R> Function() load) async {
    final session = App.of(context).session, queue = session.queue;
    bool mine(QueuedStep q) => doc == null || q.isOf(doc);
    final going = pending?.id; // sent directly, its answer on the way: the document may hold it already
    if (going == null && !queue.steps.any(mine)) return load();
    await session.flushQueue().timeout(const Duration(seconds: 5), onTimeout: () {});
    try {
      return await queue.hold(() async {
        /// Some more of the waiting steps are written.
        Future<bool> ask() async {
          final before = _written.length;
          final ids = [
            if (going != null && !_written.contains(going)) going,
            for (final q in queue.steps) if (mine(q) && !_written.contains(q.step.id)) q.step.id,
          ];
          for (var k = 0; k < ids.length && mounted; k += 100) { // a longer address is refused by a proxy (v20 A26)
            final part = ids.skip(k).take(100).toList();
            try {
              final r = await withSession(context, (s) => s.api!.get('/v1/sync/steps', token: s.token, query: {'step_id': part}));
              _written.addAll([for (final x in r['written'] as List) '$x']);
            } on ApiException catch (e) {
              if (e.status != 404) rethrow; // a server before it: the steps it has not answered are not written
            }
          }
          return _written.length > before;
        }

        await ask();
        var r = await load();
        while (mounted && await ask()) {
          r = await load();
        }
        return r;
      });
    } finally {
      unawaited(session.flushQueue());
    }
  }

  /// The document of the screen kept on the device ([loadDoc]).
  String? _keptDoc;

  /// The screen shows the copy kept on the device (the server did not answer); null = what the server answered.
  KeptDoc? fromKept;
  /// The document the server answered on this screen: a reload lost later keeps what the screen shows (as before).
  String? _loadedDoc;
  List<QueuedStep> _keptAfter = const [];
  Timer? _keptRetry;

  /// [settled] for the document of a work screen, kept on the device (review run 263): a restart while the network is
  /// still down opens the same document from its copy, with the steps the server wrote after it ([waitingOf] adds
  /// them as the steps still in the queue), and the scans go on into the queue. Only on a server with the queue.
  /// [again] loads the document again (quietly) once the device is back online: the copy does not stay on the screen.
  Future<Map<String, dynamic>> loadDoc(String doc, Future<Map<String, dynamic>> Function() load,
      {Future<void> Function()? again}) async {
    final session = App.of(context).session;
    _keptDoc = doc;
    if (session.queue.maxSteps <= 0 || !session.queue.isOpen) {
      final r = await settled(doc, load);
      refusalUnread = false;
      return r;
    }
    // a step of a screen left still on the way: nobody knows whether the answer holds it, the copy from before it does
    // not and takes it once it is written (capability review 426)
    final away = session.unsent, unsure = away != null && away.of != null && KeptDocs.takes(doc, away.of!) && away.step.id != pending?.id && session.onTheWay.contains(away.step.id);
    try {
      final r = await settled(doc, load);
      refusalUnread = false;
      _loadedDoc = doc;
      fromKept = null;
      _keptAfter = const [];
      _keptRetry?.cancel();
      _keptRetry = null;
      final included = {
        for (final q in session.queue.steps)
          if ((KeptDocs.takes(doc, q.doc) || q.isOf(doc)) && _written.contains(q.step.id)) q.step.id,
        if (pending case final p? when _written.contains(p.id)) p.id,
      };
      if (!unsure) unawaited(session.kept.keep(doc, r, included: included, warehouseId: session.scanWarehouseId));
      return r;
    } on ApiException catch (e) {
      // the copy only opens a document the screen has not got (a restart while the network is down), a reload lost
      // on an open screen says so and the screen goes on with what it shows (review v16 R2) — but not after a refusal:
      // what it shows holds the refused step, the copy does not (receive, like count seed 589736)
      if (!e.isUnanswered || !mounted || (_loadedDoc == doc && fromKept == null && !_afterRefusal)) rethrow;
      // a step on the way now may be written before the screen shows the copy: then it is neither in the copy nor in the
      // queue any more, and the goods it moved would be offered again (putaway monkey, seed 33046)
      final waiting = [for (final q in session.queue.steps) if (q.refused == null && KeptDocs.takes(doc, q.doc)) q];
      final k = await session.kept.read(doc);
      if (k == null || !mounted) rethrow;
      final first = fromKept == null;
      refusalUnread = false; // the refused step is not in the copy
      fromKept = k;
      session.queue.online = false; // no answer: the steps go into the queue at once, the header says so
      // the server is asked again in the background (no busy bar, the scans go on); once it answers, the screen loads
      // the document from it and the copy is gone — also when one answer was lost and the network is fine
      var asking = false;
      _keptRetry ??= Timer.periodic(const Duration(seconds: 5), (_) async {
        if (!mounted || fromKept == null || asking || busy || pending != null || again == null) return;
        asking = true;
        try {
          await load();
        } on Object {
          return; // still no answer
        } finally {
          asking = false;
        }
        if (!mounted || fromKept == null) return;
        session.queue.online = true;
        await again();
      });
      // the totals of the copy hold only its own steps: a step the server wrote since (it said so) is not in them
      // (receive monkey with outages, seed 29)
      _written
        ..clear()
        ..addAll(k.included);
      final after = {for (final q in k.after) q.step.id};
      _keptAfter = [
        for (final q in [...k.after, for (final w in waiting) if (!after.contains(w.step.id)) w])
          if (!k.included.contains(q.step.id)) q,
      ];
      final wh = k.warehouseId;
      if (session.lastWarehouse == null && wh != null && session.warehouseIds.contains(wh)) session.lastWarehouse = wh;
      if (k.codes != null) knownCodes.restore(k.codes!);
      final at = k.at.toLocal();
      // a refusal shown in red stays (it is why the screen loaded again)
      if (first && error == null) warn(t('offline.kept_doc', {'time': '${at.hour}:${at.minute.toString().padLeft(2, '0')}'}));
      return k.body;
    }
  }

  /// A step the server wrote on this screen: the copy of its document takes it, another step drops the copy (the
  /// screen does not foretell what it changed; the next load keeps a new one).
  void _keptWritten(Session session, WorkStep step, String? doc, String? label, Map<String, Object?>? shown) {
    final kept = _keptDoc;
    // also from a screen without a copy of its own: the ramp kept by another one loses the tag moved here (v22 A13)
    if (doc != null) unawaited(session.kept.written(QueuedStep(step, doc, label: label, shown: shown)));
    if (kept != null && (doc == null || !KeptDocs.takes(kept, doc))) unawaited(session.kept.drop(kept));
  }

  StepQueue? _watched;
  VoidCallback? _onQueue;
  void Function(QueuedStep q, Map<String, dynamic> result)? _onSent;

  /// The screen loads its document again because the server refused a step it foretold ([watchRefusals]).
  bool _afterRefusal = false;

  /// The load after a refusal was lost and there was no copy to show (a step the screen does not foretell drops it):
  /// the screen may still show the refused step as done, so [canReload] keeps "Retry" until a load comes (review run 343).
  bool refusalUnread = false;

  /// The document read again after a refusal shown now ([onRejected]). When that reading is lost, the person still reads
  /// why the step was refused, not the network error over it, and "Retry" reads the document (review run 394).
  Future<void> readAfterRefusal(Future<void> Function() load) async {
    final why = error;
    refusalUnread = true;
    await load();
    if (mounted && refusalUnread) setState(() => error = why);
  }

  /// B2 offline: a step of [doc] kept in the queue that the server refuses (e.g. the tag holds another item) was
  /// foretold on the screen — the screen loads its document again ([reload], the refused step is not in the totals
  /// any more) and says so in red; the step waits in "Not through" with what to do (receive monkey with outages).
  /// Sent again from there, it is foretold once more: the screen loads again, the red word goes (putaway monkey with a
  /// step without an answer, seed 97: the goods on their way were offered a second time).
  void watchRefusals(String doc, Future<void> Function() reload) => watchRefusalsOf((d) => d == doc, reload);

  /// [watchRefusals] for a screen whose lists many documents change (putaway: every stock row and tag moved).
  void watchRefusalsOf(bool Function(String doc) mine, Future<void> Function() reload) {
    if (_watched != null) return;
    final queue = _watched = App.of(context).session.queue;
    bool here(QueuedStep q) => mine(q.doc) || (q.of != null && q.isOf(q.of!) && mine(q.of!));
    final seen = {for (final q in queue.refused) if (here(q)) q.step.id};
    // only a step that waited was foretold: one left on another screen goes to "Not through" at once ([run]), nothing
    // here changes and the step sent now keeps its own word
    final waited = {for (final q in queue.steps) if (q.refused == null) q.step.id};
    // a step kept apart ([StepQueue.keepAside]) sent again does not say its document, so nothing here foretold it: once
    // the server has it the screen reads what it changed, or the goods would be received or picked a second time. So
    // with a step dropped though the server wrote it late (operator monkey, seed 578270), and with any step of this
    // screen sent again: a move onto the ramp adds a row nothing here foretells (putaway monkey, seed 578001)
    queue.sentListeners.add(_onSent = (q, r) {
      final droppedLate = q.step.command == StepQueue.dropCommand && r['status'] == 'written';
      if (!mounted || !(q.doc.startsWith('step:') || droppedLate || (q.again && mine(q.doc)))) return;
      _afterRefusal = refusalUnread = true; // a lost reading shows the copy, which has the step, or keeps "Retry"
      final of = q.of ?? q.doc, ours = of.startsWith('step:') || mine(of); // an item may be on another document, too
      if (ours) _doneUnder(q, r);
      reload().whenComplete(() {
        _afterRefusal = false;
        if (ours) _doneUnder(q, r); // a scan on its way chose them from the lines before the reading
      });
    });
    String? said;
    queue.addListener(_onQueue = () {
      waited.addAll([for (final q in queue.steps) if (q.refused == null) q.step.id]);
      final again = [for (final q in queue.steps) if (q.refused == null && seen.remove(q.step.id)) q];
      if (again.isNotEmpty && mounted) {
        _afterRefusal = refusalUnread = true;
        void under() {
          for (final q in again) {
            if (queue.steps.any((x) => x.step.id == q.step.id && x.refused == null)) _doneUnder(q, queued); // else written or refused meanwhile
          }
        }

        under();
        reload().whenComplete(() {
          _afterRefusal = false;
          under(); // a scan on its way chose them from the lines before the reading
        }).then((_) {
          // the reading was lost, too: why the goods are not chosen any more is said, not the network
          if (mounted && error != null && heldBack != null && again.any((q) => q.step.id == _letGoFor)) setState(() => error = heldBack);
          if (mounted && error != null && error == said && !queue.refused.any(here)) setState(() => error = null);
        });
      }
      final fresh = [for (final q in queue.refused) if (here(q) && seen.add(q.step.id) && waited.contains(q.step.id)) q];
      if (fresh.isEmpty || !mounted) return;
      _afterRefusal = refusalUnread = true;
      reload().whenComplete(() => _afterRefusal = false).then((_) {
        if (mounted) fail(said = t('offline.refused_here', {'label': (fresh.first.label ?? fresh.first.step.command).split('\n').first}));
      });
    });
  }

  /// Steps of the queue the server has written though their answer has not come (review run 256): not added again.
  final _written = <String>{};

  /// [step] is in what the screen loaded: it is not taken off (or added) here a second time.
  bool isRead(WorkStep step) => _written.contains(step.id);

  /// The steps of [doc] (null = of every document) still waiting in the queue (not refused, not written by the
  /// server), in their order — on a copy kept on the device first the steps the server wrote after it ([loadDoc]).
  Iterable<QueuedStep> waitingOf(String? doc) {
    final after = fromKept != null && (doc == null || doc == _keptDoc)
        ? [for (final q in _keptAfter) if (q.refused == null) q] // refused since the copy was read: not in its totals
        : const <QueuedStep>[];
    final ids = {for (final q in after) q.step.id};
    return [
      ...after,
      ...App.of(context).session.queue.steps.where((q) =>
          (doc == null || q.isOf(doc)) && q.refused == null && !_written.contains(q.step.id) && !ids.contains(q.step.id)),
    ];
  }

  /// The answer of [runQueued] when the step went into the queue.
  static const queued = <String, dynamic>{'queued': true};

  /// A step that never goes offline (e.g. finishing a document) after steps of its document kept in the queue: they
  /// go first; while they wait for the network (or the server refused one) the step is not sent.
  /// A document is not closed before a step kept apart from its queue either ([StepQueue.keepAside]), nor before one
  /// still kept outside it ([Session.unsent]) - also in a warehouse that keeps no steps without network: "Not through"
  /// sends them there too.
  /// Nor is a parcel closed before goods put into it under another document: from a cart (the run), at the merge place, or
  /// picked in a run and closed from the list of the parts (review run 389). [openParcels]: the open parcels of the order,
  /// asked only when such a step waits and [step] closes whatever parcel is open (close_open) - there may be more of them
  /// than the screen knows.
  /// Nor is a run let go (leave_run, review run 392): the server refuses the goods of its cart sent again, and offers the next picker what lies in the parcel already.
  /// [also]: the other documents its goods are kept under (the orders of its slots).
  Future<Map<String, dynamic>?> runAfterQueue(WorkStep step, String doc,
      {String? label, Future<Set<int>> Function()? openParcels, Iterable<String> also = const []}) async {
    final session = App.of(context).session;
    // a new label, or a closed parcel opened again, closes the open parcel of the order (close_open, review run 386)
    final closes = const {'close_receipt', 'close_parcel', 'finish_location', 'cancel_return', 'leave_run'}.contains(step.command) ||
        step.args['close_open'] == true;
    // the goods waiting for the very parcel opened again do not stop it: they can be settled only once it is open
    bool forIt(QueuedStep q) => step.command == 'reopen_parcel' && q.step.args['parcel_id'] == step.args['parcel_id'];
    // a step without an answer left on another screen, its notice still open, is not in the queue yet (review run 383)
    for (var u = session.unsent; closes && u != null && u.step.id != step.id; u = session.unsent) {
      if (!await session.setUnsentAside()) {
        if (mounted) fail(t('offline.older_first', {'label': (u.label ?? u.step.command).split('\n').first}));
        return null;
      }
      if (!mounted) return null;
    }
    // close_open closes only the parcel of the same part of the order: a pick of another part does not wait for it
    bool otherPart(QueuedStep q) {
      final d = q.of ?? q.doc;
      return step.command != 'close_parcel' && d != doc && [d, doc].every((x) => x.startsWith('pick:') && x.split(':').length == 3);
    }
    bool elsewhere(QueuedStep q) => q.step.args['parcel_id'] is int && !q.isOf(doc) && !forIt(q) && !otherPart(q);
    final closing = {
      if (step.command == 'close_parcel') step.args['parcel_id'],
      if (step.args['close_open'] == true && openParcels != null && session.queue.steps.any(elsewhere)) ...await openParcels(),
    };
    if (!mounted) return null;
    bool holds(QueuedStep q) => (q.isOf(doc) && !forIt(q)) || also.any(q.isOf) || (elsewhere(q) && closing.contains(q.step.args['parcel_id']));
    List<QueuedStep> left() => [for (final q in session.queue.steps) if (closes ? holds(q) : q.doc == doc) q];
    heldBack = null;
    if (left().isNotEmpty) await session.flushQueue();
    if (!mounted || heldBack != null) return null; // the older one of these goods went with it ([_doneUnder])
    final still = left();
    if (still.isNotEmpty) {
      // a step in "Not through" waits for the person, not for the network (picker seed 836807)
      fail(t(still.any((q) => q.refused != null) ? 'offline.doc_refused' : 'offline.doc_waits', {'n': still.length}));
      return null;
    }
    return run(step, label: label, of: doc);
  }

  /// Called after the server refused a step (e.g. reload when the task is already closed).
  Future<void> onRejected(ApiException e) async {}

  /// Sends the pending step again (or loads again what the screen could not load, see [canReload]).
  Future<void> retry();

  /// The screen has nothing to work with because its load failed: the error keeps "Retry", which loads again.
  bool get canReload => false;

  /// Error (red block), warning (orange) or success (green) above what to scan.
  /// [kind] ('error' | 'warn' | 'ok') is the key of the block (work.error …), so a test can tell a refusal from a
  /// green "done" (review v16 T8); the text keeps the key work.message.
  Widget banner(Color color, Color fg, IconData icon, String text, {bool withRetry = false, String kind = 'error'}) {
    final small = isCompact(context);
    final message = Row(children: [
      Icon(icon, size: small ? 26 : 40, color: fg),
      SizedBox(width: small ? 8 : 14),
      Expanded(
        child: Text(text,
            key: const Key('work.message'),
            style: TextStyle(fontSize: small ? 16 : 20, height: 1.2, fontWeight: FontWeight.w800, color: fg)),
      ),
    ]);
    final style = OutlinedButton.styleFrom(
      foregroundColor: fg,
      backgroundColor: Colors.transparent,
      side: BorderSide(color: fg, width: 2),
    );
    // on the Zebra with the large font the word "Retry" beside the text left it a few letters a line: the banner grew
    // past the screen and "Retry" with it (systematic putaway flow) — there the button is the icon alone
    final again = small
        ? IconButton.outlined(
            key: const Key('work.retry'),
            tooltip: t('common.retry'),
            style: style,
            onPressed: busy ? null : retry,
            icon: const Icon(Icons.refresh, size: 28))
        : OutlinedButton.icon(
            key: const Key('work.retry'),
            style: style,
            onPressed: busy ? null : retry,
            icon: const Icon(Icons.refresh),
            label: Text(t('common.retry')),
          );
    return Material(
        key: Key('work.$kind'),
        color: color,
        child: Padding(
          padding: small ? const EdgeInsets.fromLTRB(10, 6, 8, 6) : const EdgeInsets.fromLTRB(18, 14, 12, 14),
          child: withRetry ? Row(children: [Expanded(child: message), const SizedBox(width: 6), again]) : message,
        ),
      );
  }

  /// A step without an answer always keeps "Retry" on screen, whatever cleared the error text meanwhile.
  bool get retryShown => pending != null || canReload;

  /// The current error or info, for [WorkScaffold.messages].
  List<Widget> messages(ThemeData theme) {
    final c = theme.extension<StowColors>()!;
    final again = retryShown;
    final text = error ?? (again ? t('err.network') : null);
    return [
      if (text != null) banner(c.errorBlock, Colors.white, Icons.error, text, withRetry: again),
      if (info != null && text == null)
        infoWarn
            ? banner(c.warnContainer, c.onWarnContainer, Icons.warning, info!, kind: 'warn')
            : banner(c.doneBlock, Colors.white, Icons.check_circle, info!, kind: 'ok'),
    ];
  }

  /// The codes of the document of the screen, read without a call ([KnownCodes], B2).
  final knownCodes = KnownCodes();

  /// Asks ahead, in the background, what the codes the document expects are (its `codes`) in the warehouse the
  /// screen scans in ([scanHere]); a scan of them then needs no call and no network.
  void learnCodes(Getter get, Object? codes, {int? warehouseId}) {
    if (codes is! List || codes.isEmpty || !mounted) return;
    final session = App.of(context).session, doc = _keptDoc, live = fromKept == null;
    unawaited(knownCodes.learn(get, codes, warehouseId: warehouseId ?? session.scanWarehouseId).then((_) {
      // the answers go with the copy of the document: its codes are read after a restart without network too
      if (doc != null && live && knownCodes.length > 0) unawaited(session.kept.keepCodes(doc, knownCodes.toJson()));
    }));
  }

  /// AI review v19 #2 A3: a code of the shape of the warehouse's labels becomes a label only after this yes — a misread
  /// maker's code or a typo is not a tag for good. true = stick it as a new label.
  Future<bool> askAdopt(String code) async =>
      await askYesNo(t('tag.adopt_q', {'code': code}), icon: Icons.new_label_outlined, careful: true,
          detail: t('tag.adopt_detail'), yes: t('tag.adopt_yes'), no: t('tag.adopt_no')) ==
      true;

  /// What a scanned code is ([scanCode]) in the warehouse of this device (AI review v19 #2 A9: the screen's own
  /// [warehouseId], else the only warehouse of the server or that of the last place scanned here), asking before a
  /// code that differs only by O/0 or I/1 is read as another (A2), and which one is meant when an SKU is also a label
  /// or a place (A10).
  Future<Scanned> scanHere(Getter get, String code,
      {String context = 'any', int? warehouseId, Map<String, Object?> extra = const {}}) async {
    final session = App.of(this.context).session;
    var s = await scanCode(get, code,
        context: context,
        warehouseId: warehouseId ?? session.scanWarehouseId,
        confirm: askSuggested,
        extra: extra,
        known: knownCodes,
        offline: session.codes);
    if (s.data['known'] == true) uiLog.add('msg', {'level': 'scan_known', 'code': s.code, 'kind': s.kind});
    final place = s.matches.contains('tag') ? 'tag' : (s.matches.contains('location') ? 'location' : null);
    if (place != null && s.matches.contains('item') && s.borrower == null && mounted) {
      final goods = await askYesNo(t('scan.both_q', {'code': s.code}),
              careful: true, yes: t('scan.both_item'), no: t(place == 'tag' ? 'scan.both_tag' : 'scan.both_place')) ==
          true;
      s = Scanned({
        ...s.data,
        'kind': goods ? 'item' : place,
        'matches': [goods ? 'item' : place],
        'location': goods ? null : s.location,
        'items': goods ? s.items : const <Map<String, dynamic>>[],
      });
    }
    final wh = s.location?['warehouse_id'];
    if (s.isPlace && wh is int) session.lastWarehouse = wh;
    return s;
  }

  /// AI review v19 #2 A2: the scanned code differs from the only known code by O/0 or I/1 — the other code is read only
  /// after this yes (old labels of one batch differ in the last character). true = the label is [suggested].
  Future<bool> askSuggested(String scanned, String suggested) async =>
      await askYesNo(t('scan.suggest_q', {'code': suggested, 'typed': scanned}), careful: true,
          detail: t('scan.suggest_detail'), yes: t('scan.suggest_yes', {'code': suggested}),
          no: t('scan.suggest_no', {'typed': scanned})) ==
      true;

  /// Question in a panel at the bottom, under the thumb; it cannot be dismissed without an answer.
  /// [yes] / [no] name what each answer does (paper test 16.12.: a bare Yes/No to "is it not there?" says nothing);
  /// [detail] = what follows, smaller under the question. [careful]: see [PadAnswer.careful].
  /// true = yes, false = the "no" answer. [escapeNo] false: ESC is no answer (null), for a question whose "no" loses
  /// something (review v18 M2); otherwise ESC answers "no" as the pickers are used to.
  Future<bool?> askYesNo(String text,
          {IconData icon = Icons.help, bool careful = false, bool escapeNo = true, String? yes, String? no,
          String? detail}) {
    Sounds.cue(Cue.attention);
    return showModalBottomSheet<bool>(
        context: context,
        isDismissible: false,
        enableDrag: false,
        isScrollControlled: true,
        builder: (ctx) {
          final cs = Theme.of(ctx).colorScheme;
          // Each answer takes a tap anywhere in its half of the bottom strip, not only on the button: on the pilot
          // Zebra a tap on the edge of "Yes" did nothing for 25 s (video 11. 12.).
          Widget zone(Key key, EdgeInsets pad, VoidCallback onTap, Widget button) => Expanded(
                child: GestureDetector(
                  key: key,
                  behavior: HitTestBehavior.opaque,
                  onTap: onTap,
                  child: Padding(padding: pad, child: button),
                ),
              );
          const half = StowSizes.gapSecondary / 2;
          // a named answer is a few words: smaller letters, so it fits half the strip in two lines
          const named = WidgetStatePropertyAll(TextStyle(fontSize: 18, height: 1.15, fontWeight: FontWeight.w800));
          return PadAnswer(careful: careful, escapeNo: escapeNo, child: SafeArea(
            top: false,
            child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
              Icon(icon, size: 48),
              const SizedBox(height: 12),
              Flexible(
                child: Padding(
                  padding: const EdgeInsets.symmetric(horizontal: 20),
                  child: SingleChildScrollView(
                    child: Column(mainAxisSize: MainAxisSize.min, children: [
                      Text(text, textAlign: TextAlign.center, style: Theme.of(ctx).textTheme.headlineSmall),
                      if (detail != null) ...[
                        const SizedBox(height: 8),
                        Text(detail,
                            key: const Key('ask.detail'),
                            textAlign: TextAlign.center,
                            style: TextStyle(fontSize: 17, height: 1.25, color: cs.onSurfaceVariant)),
                      ],
                    ]),
                  ),
                ),
              ),
              const SizedBox(height: 12),
              Builder(
                builder: (inPanel) => Row(children: [
                  zone(const Key('ask.no.zone'), const EdgeInsets.fromLTRB(20, 12, half, 20), () => Navigator.pop(ctx, false),
                      OutlinedButton.icon(
                        key: const Key('ask.no'),
                        style: no == null ? StowTheme.answerNo(cs) : StowTheme.answerNo(cs).copyWith(textStyle: named),
                        onPressed: () => Navigator.pop(ctx, false),
                        icon: Icon(no == null ? Icons.close : Icons.arrow_back),
                        label: Text(no ?? t('ask.no').toUpperCase(), textAlign: TextAlign.center),
                      )),
                  zone(const Key('ask.yes.zone'), const EdgeInsets.fromLTRB(half, 12, 20, 20), () => PadAnswer.yes(inPanel),
                      FilledButton.icon(
                        key: const Key('ask.yes'),
                        style: yes == null ? StowTheme.answerYes() : StowTheme.answerYes().copyWith(textStyle: named),
                        onPressed: () => PadAnswer.yes(inPanel),
                        icon: const Icon(Icons.check),
                        label: Text(yes ?? t('ask.yes').toUpperCase(), textAlign: TextAlign.center),
                      )),
                ]),
              ),
            ]),
          ));
        },
      );
  }
}

/// Quantity with big round − / + buttons; the number can also be typed.
class QtyField extends StatelessWidget {
  const QtyField({
    super.key,
    required this.controller,
    required this.uom,
    required this.fieldKey,
    this.small = false,
    this.min = 0,
    this.max,
  });

  final TextEditingController controller;
  final String uom;
  final Key fieldKey;
  final bool small; // one line inside a card (returns)
  final num min; // − stops here (picking: 1 — "0" was only a refusal, pilot 16.12.)
  final num? max; // + stops here (picking: what the task takes at the place)

  void _add(int d) {
    var q = (num.tryParse(controller.text.replaceAll(',', '.')) ?? 0) + d;
    if (max != null && q > max!) q = max!;
    if (q < min) q = min;
    controller.text = qtyText(q);
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final st = context.stowText;
    final size = small ? 56.0 : StowSizes.qtyButton;
    final style = StowTheme.qtyButton(cs).copyWith(
      minimumSize: WidgetStatePropertyAll(Size.square(size)),
      iconSize: WidgetStatePropertyAll(small ? 28 : 44),
    );
    return Row(children: [
      IconButton.outlined(style: style, onPressed: () => _add(-1), icon: const Icon(Icons.remove)),
      const SizedBox(width: 8),
      Expanded(
        child: ScanThrough(
          controller: controller,
          child: TextField(
            key: fieldKey,
            controller: controller,
            textAlign: TextAlign.center,
            style: small ? st.countHero.copyWith(fontSize: 34) : st.countHero,
            keyboardType: const TextInputType.numberWithOptions(decimal: true),
            decoration: InputDecoration(
              filled: false,
              isDense: true,
              contentPadding: const EdgeInsets.symmetric(vertical: 4),
              suffixText: uom,
              suffixStyle: small ? st.countUnit.copyWith(fontSize: 16) : st.countUnit,
              hintText: '0',
              hintStyle: (small ? st.countHero.copyWith(fontSize: 34) : st.countHero).copyWith(color: cs.outlineVariant),
              border: InputBorder.none,
              enabledBorder: InputBorder.none,
              focusedBorder: UnderlineInputBorder(borderSide: BorderSide(color: cs.onSurface, width: 3)),
            ),
          ),
        ),
      ),
      const SizedBox(width: 8),
      IconButton.outlined(style: style, onPressed: () => _add(1), icon: const Icon(Icons.add)),
    ]);
  }
}

/// Expiry date ("best before") from the package of the goods; the earliest usable lot is picked first.
Future<DateTime?> pickBestBefore(BuildContext context, DateTime? current) {
  final now = DateTime.now();
  return pickDate(context, current ?? now, DateTime(now.year - 5), DateTime(now.year + 20));
}

/// The date picker of the work screens; a scan while it is open is said so ([RefuseScans]).
Future<DateTime?> pickDate(BuildContext context, DateTime initial, DateTime first, DateTime last) => showDatePicker(
    context: context,
    initialDate: initial,
    firstDate: first,
    lastDate: last,
    builder: (_, child) => RefuseScans(child: child!));

/// "2026-12-05" — a date as the server takes it.
String isoDate(DateTime d) =>
    '${d.year}-${d.month.toString().padLeft(2, '0')}-${d.day.toString().padLeft(2, '0')}';

/// A scan on a screen that takes none (a list, the menu): said at the bottom with a buzz, never lost in silence.
/// Taps go through it: as a snack bar it covered the lower order cards on the Zebra for 5 s, and the next tap on the
/// order did nothing (field test #70, 12:45). It goes away with the screen (another page opened or closed).
void sayNotHere(BuildContext context, String text) {
  Sounds.buzz();
  uiLog.message('warn', text);
  clearNotHere();
  final overlay = Overlay.of(context, rootOverlay: true);
  late final OverlayEntry entry;
  entry = OverlayEntry(builder: (context) => _NotHere(text: text, onEnd: () => _remove(entry)));
  _notHere = entry;
  overlay.insert(entry);
}

OverlayEntry? _notHere;

void _remove(OverlayEntry entry) {
  if (_notHere == entry) _notHere = null;
  if (entry.mounted) entry.remove();
}

/// Takes the warning of [sayNotHere] away (a new page or the way back to the one before).
void clearNotHere() {
  final e = _notHere;
  if (e != null) _remove(e);
}

class _NotHere extends StatefulWidget {
  const _NotHere({required this.text, required this.onEnd});

  final String text;
  final VoidCallback onEnd;

  @override
  State<_NotHere> createState() => _NotHereState();
}

class _NotHereState extends State<_NotHere> {
  Timer? _timer;

  @override
  void initState() {
    super.initState();
    _timer = Timer(const Duration(seconds: 5), widget.onEnd);
  }

  @override
  void dispose() {
    _timer?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    return Positioned(
      left: 12,
      right: 12,
      bottom: 16,
      child: IgnorePointer(
        child: SafeArea(
          child: Material(
            key: const Key('scan.not_here'),
            color: scheme.inverseSurface,
            elevation: 6,
            borderRadius: BorderRadius.circular(8),
            child: Padding(
              padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
              child: Text(widget.text,
                  style: TextStyle(fontSize: 18, fontWeight: FontWeight.w700, color: scheme.onInverseSurface)),
            ),
          ),
        ),
      ),
    );
  }
}

final _ssccRe = RegExp(r'^(?:00)?([0-9]{18})$');

/// SSCC of a parcel label: 18 digits, also printed as GS1-128 with the application identifier (00) in front
/// (review v16 A10); null when the code is not a parcel label.
String? ssccOf(String code) => _ssccRe.firstMatch(code)?.group(1);

final _webRe = RegExp(r'^(https?://|www\.)', caseSensitive: false);

/// A maker's QR code with a web address, read instead of the EAN next to it (pilot video 11. 12.: "Wrong item:
/// http://qr.example.com/…" and the picker did not know why).
bool isWebLink(String code) => _webRe.hasMatch(code.trim());

/// A line with a check mark: done or still to do.
Widget checkLine(bool done, String text) => Builder(
      builder: (context) => Padding(
        padding: const EdgeInsets.symmetric(vertical: 4),
        child: Row(children: [
          Icon(done ? Icons.check_circle : Icons.radio_button_unchecked,
              size: 26, color: done ? context.stowColors.done : Theme.of(context).colorScheme.onSurfaceVariant),
          const SizedBox(width: 10),
          Expanded(child: Text(text, style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w600))),
        ]),
      ),
    );

/// A stock quantity as the person writes it: digits, at most one decimal point or comma, at most 3 decimal places
/// that are not zero (thousandths, like the server) — no exponent, no sign (review v17 S5).
final _qtyText = RegExp(r'^(\d+)(?:[.,](\d*))?$');

/// Quantity from the field; null when it is not a number greater than zero in thousandths. The text is checked before
/// it becomes a number, so 0.00000000012 or 1e-10 is refused here instead of being rounded into another quantity.
/// [zero]: 0 is a valid answer (a count that found nothing).
num? parseQty(String text, {bool zero = false}) {
  final m = _qtyText.firstMatch(text.trim());
  if (m == null || (m.group(2) ?? '').replaceFirst(RegExp(r'0+$'), '').length > 3) return null;
  final q = num.tryParse(text.trim().replaceAll(',', '.'));
  return q == null || q < 0 || (q == 0 && !zero) ? null : q;
}

/// "2.000" -> "2", "1.500" -> "1.5"; a number with an exponent keeps its order ("1.2e-10" stays).
String formatQty(String q) {
  if (!q.contains('.') || q.contains(RegExp('[eE]'))) return q;
  var s = q.replaceFirst(RegExp(r'0+$'), '');
  if (s.endsWith('.')) s = s.substring(0, s.length - 1);
  return s;
}

/// A quantity computed on the device (sum, difference) as the server writes it: at most thousandths.
String qtyText(num q) => formatQty(q is int ? '$q' : q.toStringAsFixed(3));

/// The differences of a receipt before closing it: the first [shown] lines, the rest only as a count — with a hundred
/// differences the question would be a wall of text (pilot test 20.12.). The answers stay under it either way.
String receiptDiffText(T t, List diff, String Function(Object? lineNo) skuOf, {int shown = 5}) {
  final rows = diff.cast<Map<String, dynamic>>();
  return [
    for (final d in rows.take(shown))
      t('recv.diff_line', {
        'sku': skuOf(d['line_no']),
        'received': formatQty('${d['received']}'),
        'expected': formatQty('${d['expected']}'),
      }),
    if (rows.length > shown) t('recv.diff_more', {'n': rows.length - shown}),
  ].join('\n');
}
