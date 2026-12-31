import 'dart:async';

import 'package:flutter/material.dart';

import '../app_scope.dart';
import '../strings.dart';
import 'work_steps.dart';

/// At most this many lines in one step of a receipt or issue: the request model of the API (stowmesh/api/commands.py,
/// review v17 S4).
const maxStepLines = 100;

/// "12 lines"; near the limit "95 lines of 100" — the person sees the end coming.
/// Lines over the limit are named apart: "100 lines of 100 + 1 line".
String linesOfMax(T t, int n) => n > maxStepLines
    ? '${linesOfMax(t, maxStepLines)} + ${t.n('iss.lines', n - maxStepLines)}'
    : n >= maxStepLines - 10
    ? t('lines.of_max', {'lines': t.n('iss.lines', n), 'max': '$maxStepLines'})
    : t.n('iss.lines', n);

/// What a step of [lines] did, in words, one line each: the list "Not through" shows them when the server refuses it
/// later (review v21), the goods are already carried.
String linesLabel(T t, List<({String qty, String uom, String sku, String place})> lines) => [
      if (lines.length > 1) '${t.n('iss.lines', lines.length)} · ${lines.first.place}',
      for (final l in lines) '${l.qty} ${l.uom} · ${l.sku} · ${l.place}',
    ].join('\n');

/// Lines collected on a screen before one step sends them all (receipt without a document, issue): kept on the device
/// at every change and offered back when the same person opens the screen again — after a forced logout, the idle
/// limit or a restart of the app (review v17 S3).
mixin LineDraft<W extends StatefulWidget> on State<W>, WorkSteps<W> {
  /// Which screen ('receive_free', 'issue').
  String get draftName;

  /// What to keep now; null when there is nothing (no lines). While the lines are being sent it names their step ('step')
  /// and how many of the first lines are in it ('sent'): the session drops the lines once the step has its own record
  /// ([Session.stepsKept]), never before (capability review 491).
  Map<String, Object?>? draftNow();

  void restoreDraft(Map<String, dynamic> draft);

  @override
  (String, Map<String, Object?>)? get linesBack {
    final d = draftNow();
    return d == null ? null : (draftName, d);
  }

  bool _offered = false;

  /// After every change of the lines or the fields.
  void keepDraft() => unawaited(App.of(context).session.saveDraft(draftName, draftNow()));

  /// Sent, or dropped by the person.
  void dropDraft() => unawaited(App.of(context).session.saveDraft(draftName, null));

  /// Once, when the screen opens: the kept lines of this person, restored or dropped by their answer. Only the explicit
  /// "Drop" drops them; ESC (no answer) leaves the screen with the lines still kept, asked again next time (review
  /// v18 M2) — staying would start new lines that overwrite the kept ones.
  Future<void> offerDraft() async {
    if (_offered) return;
    _offered = true;
    final d = await App.of(context).session.readDraft(draftName);
    final n = d?['lines'] is List ? (d!['lines'] as List).length : 0;
    if (d == null || !mounted) return;
    if (n == 0) return dropDraft();
    final back = await askYesNo(t('draft.restore_q', {'n': t.n('iss.lines', n)}),
        icon: Icons.restore, escapeNo: false, detail: t('draft.restore_detail'), yes: t('draft.restore'),
        no: t('draft.drop'));
    if (!mounted) return;
    if (back == true) {
      setState(() => restoreDraft(d));
    } else if (back == false) {
      dropDraft();
    } else {
      await Navigator.of(context).maybePop();
    }
  }
}
