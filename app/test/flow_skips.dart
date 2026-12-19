import 'dart:io';

import 'package:flutter_test/flutter_test.dart';

/// Declared combinations of a systematic flow where an action is not offered (review v17 S6). A combination that is not
/// offered and is not in test/flow_skips.txt fails the test: a button that disappeared from a screen must not pass as
/// "not offered". A declared one that is offered again fails too, so the list stays exact.
/// The list is written by `python -m tools.flow_skips` (FLOW_SKIPS_RECORD=1 prints every skip) and reviewed in the diff.
const flowSkipsFile = 'test/flow_skips.txt';

Set<String>? _declared;

Set<String> get declaredFlowSkips => _declared ??= File(flowSkipsFile).existsSync()
    ? {
        for (final l in File(flowSkipsFile).readAsLinesSync())
          if (l.trim().isNotEmpty && !l.startsWith('#')) l.trim(),
      }
    : {};

String flowSkipKey(String flow, String state, String action, bool zebra) =>
    '$flow | $state | $action${zebra ? ' | zebra' : ''}';

/// What is wrong with the combination [key] that was ([offered]) or was not offered; null = as declared.
String? flowSkipProblem(String key, {required bool offered, Set<String>? declared}) {
  final listed = (declared ?? declaredFlowSkips).contains(key);
  if (!offered && !listed) {
    return 'not offered and not a declared skip ($flowSkipsFile): did a required action disappear? '
        'If it is right, add the line: $key';
  }
  if (offered && listed) return 'offered, but declared as not offered: remove the line from $flowSkipsFile: $key';
  return null;
}

bool get _recording => Platform.environment['FLOW_SKIPS_RECORD'] == '1';

/// The action was not offered: a declared skip is skipped, anything else fails.
void flowNotOffered(String flow, String state, String action, bool zebra) {
  final key = flowSkipKey(flow, state, action, zebra);
  if (_recording) {
    // ignore: avoid_print
    print('FLOW-SKIP $key');
  } else if (flowSkipProblem(key, offered: false) case final problem?) {
    fail(problem);
  }
  markTestSkipped('"$action" is not offered in "$state"');
}

/// The action was offered: it must not be on the list of skips.
void flowOffered(String flow, String state, String action, bool zebra) {
  if (_recording) return;
  if (flowSkipProblem(flowSkipKey(flow, state, action, zebra), offered: true) case final problem?) fail(problem);
}
