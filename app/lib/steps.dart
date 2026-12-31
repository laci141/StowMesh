import 'dart:math';

import 'api.dart';
import 'session.dart';

final _rnd = Random.secure();

/// Random UUID (version 4) — the id of one step of work.
String newStepId() {
  final b = List<int>.generate(16, (_) => _rnd.nextInt(256));
  b[6] = (b[6] & 0x0f) | 0x40;
  b[8] = (b[8] & 0x3f) | 0x80;
  final h = b.map((x) => x.toRadixString(16).padLeft(2, '0')).join();
  return '${h.substring(0, 8)}-${h.substring(8, 12)}-${h.substring(12, 16)}-${h.substring(16, 20)}-${h.substring(20)}';
}

/// One command of the warehouse worker. Its id stays the same when the step is sent again (lost answer,
/// Wi-Fi gone, waiting for a replan), so the server writes it at most once.
class WorkStep {
  WorkStep(this.command, this.args, {this.item})
      : id = newStepId(),
        at = serverNow(); // B2: on the server's clock (design 20, 4.3)

  WorkStep._(this.command, this.args, this.id, this.at, this.item);

  final String command;
  final Map<String, Object?> args;
  final String id;
  final DateTime at; // when the person did it, not when it reached the server

  /// The item the person had in hand, for a step that names only a row of the server (stock, task, line): after a
  /// restored backup the row may be of other goods, and the server refuses the step (review v22 A5).
  final int? item;

  /// The same step (id, time of the scan) with corrected data — a refused step sent again (K26).
  WorkStep withArgs(Map<String, Object?> args) => WorkStep._(command, args, id, at, item);

  /// It says what happened to goods (also a whole tag moved, or an order merged into a parcel), not only to a document.
  bool get hasGoods => command == 'merge_order' || args.keys.any((k) => k == 'qty' || k == 'tag_code' || k.endsWith('_lines'));

  /// The row of the server or the item its quantity is counted on: a later step of the same document with the same one
  /// may be this work done again (capability review 425). A count of a tag names only the tag (450). A whole tag moved
  /// again only goes elsewhere: null.
  String? get goodsKey => goodsOf(args);

  /// [goodsKey] of a step with [args].
  static String? goodsOf(Map<String, Object?> args) {
    if (args['qty'] == null) return null;
    for (final k in const ['loan_id', 'inbound_line_id', 'task_id', 'stock_id', 'item_id', 'tag_code']) {
      if (args[k] != null) return '$k:${args[k]}';
    }
    return null;
  }

  /// What goods a step that is a document of its own is about (an issue, a receipt without a document, new goods): two
  /// such steps have no document in common, only these. New goods without any code are known only as such.
  Set<String> get ownGoods {
    final lines = [
      for (final k in const ['issue_lines', 'receipt_lines'])
        if (args[k] case final List l) for (final x in l) if (x is Map) 'item_id:${x['item_id']}',
    ];
    if (lines.isNotEmpty) return lines.toSet();
    final codes = {for (final k in const ['item_id', 'barcode', 'tag_code']) if (args[k] != null) '$k:${args[k]}'};
    return codes.isEmpty && command == 'capture_new_goods' ? {'no code'} : codes;
  }

  Map<String, Object?> get body => {'step_id': id, 'client_time': at.toIso8601String(), ...args};

  /// Kept on the device for a step whose result is not known (review v17 V5): the same id after a restart.
  Map<String, Object?> toJson() => {'command': command, 'args': args, 'id': id, 'at': at.toIso8601String(), 'item': ?item};

  static WorkStep? fromJson(Object? j) {
    if (j is! Map || j['command'] is! String || j['id'] is! String || j['args'] is! Map) return null;
    final at = DateTime.tryParse('${j['at']}');
    if (at == null) return null;
    return WorkStep._(j['command'] as String, Map<String, Object?>.from(j['args'] as Map), j['id'] as String, at,
        j['item'] is int ? j['item'] as int : null);
  }
}

/// Sends the step. When the server answers "waiting for a replan" (202), it processes the replan requests
/// and sends the same step again.
/// The whole step goes under the person who started it, also when a colleague logs in meanwhile (review v21).
Future<Map<String, dynamic>> runStep(Session s, WorkStep step, {int maxReplans = 3}) async {
  s.onTheWay.add(step.id);
  try {
    return await _runStep(s, step, maxReplans);
  } finally {
    s.onTheWay.remove(step.id);
  }
}

Future<Map<String, dynamic>> _runStep(Session s, WorkStep step, int maxReplans) async {
  final api = s.api!, token = s.token;
  for (var round = 0;; round++) {
    final r = await api.post('/v1/commands/${step.command}',
        token: token, body: {...step.body, if (s.stepItem) 'step_item_id': ?step.item});
    s.codes.serverLost = false; // it answers again: the next scan asks it where things lie (tag store seed 19)
    if (r['status'] != 'pending_replan') return r;
    if (round >= maxReplans) {
      throw ApiException(409, 'pending_replan', '${r['message'] ?? ''}', r, r['lang'] as String?);
    }
    for (final id in (r['replan_ids'] as List? ?? const [])) {
      await api.post('/v1/commands/process_replan',
          token: token, body: WorkStep('process_replan', {'request_id': id}).body);
    }
    // Expired goods are never taken: the order got another lot, the same scan would not go through again.
    if (r['code'] == 'expired') throw ApiException(409, 'expired', '${r['message'] ?? ''}', r, r['lang'] as String?);
  }
}
