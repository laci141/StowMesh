import 'dart:async';

import 'package:flutter/material.dart';

import '../api.dart';
import '../app_scope.dart';
import '../code_kind.dart';
import '../scan.dart';
import '../steps.dart';
import '../strings.dart';
import '../widgets/scan_bar.dart';
import '../theme/stow_theme.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';
import '../theme/activity.dart';
import 'new_goods.dart';

/// Open receipts (expected or being received).
class ReceiveListScreen extends StatefulWidget {
  const ReceiveListScreen({super.key});

  @override
  State<ReceiveListScreen> createState() => _ReceiveListScreenState();
}

class _ReceiveListScreenState extends State<ReceiveListScreen> with WorkSteps {
  List<Map<String, dynamic>>? _rows;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_rows == null && !busy) _load();
  }

  Future<void> _load() async {
    startBusy();
    try {
      final r = await loadDoc('list:receipts', () => withSession(context, (s) => s.api!.get('/v1/inbound-orders', token: s.token, query: {
            'status': ['expected', 'receiving'],
            'kind': ['purchase', 'transfer_in'], // returns have their own screen (reason and condition)
            'limit': 200,
          })), again: _load);
      if (!mounted) return;
      setState(() => _rows = (r['rows'] as List).cast<Map<String, dynamic>>());
    } catch (e) {
      fail(e);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Future<void> retry() async {}

  Future<void> _open(Map<String, dynamic> o) async {
    setState(() => error = null);
    final message = await Navigator.push<Object>(context,
        stowRoute(context, (_) => ReceiveOrderScreen(orderId: o['order_id'] as int, docNo: '${o['erp_doc_no']}')));
    if (!mounted) return;
    if (message is String) ok(message);
    if (message is GoneMeanwhile) warn(message.text);
    await guard(_load);
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final rows = _rows;
    final muted = theme.colorScheme.onSurfaceVariant;
    return WorkScaffold(
      title: t('recv.title'),
      busy: busy,
      error: error,
      actions: [
        IconButton(tooltip: t('common.refresh'), icon: const Icon(Icons.refresh), onPressed: busy ? null : () => guard(_load)),
      ],
      messages: messages(theme),
      body: ListView(
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: [
          if (rows != null && rows.isEmpty) EmptyState(icon: Icons.local_shipping_outlined, title: t('recv.empty')),
          if (rows != null && rows.isNotEmpty) ListHeader(t.n('recv.n', rows.length)),
          for (final o in rows ?? const <Map<String, dynamic>>[])
            ListCard(
              key: Key('recv.order.${o['order_id']}'),
              onTap: busy ? null : () => _open(o),
              leading: Icon(o['status'] == 'receiving' ? Icons.pending_actions : Icons.local_shipping_outlined, size: 30),
              trailing: CountOf(
                value: formatQty('${o['qty_received']}'),
                of: formatQty('${o['qty_expected']}'),
                label: t('recv.qty_received'),
              ),
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text('${o['erp_doc_no']}', style: monoStyle(context, 22, Theme.of(context).colorScheme.primary)),
                Text([if (o['supplier_ref'] != null) '${o['supplier_ref']}', t('recv.lines', {'n': o['line_count']})]
                    .join(' · '), style: TextStyle(fontSize: 15, color: muted)),
              ]),
            ),
        ],
      ),
    );
  }
}

/// One line of the receipt.
class RecvLine {
  RecvLine.fromJson(Map<String, dynamic> j)
      : id = j['line_id'] as int,
        no = j['line_no'] as int,
        itemId = j['item_id'] as int?,
        sku = '${j['sku'] ?? j['erp_item_code']}',
        itemName = '${j['item_name'] ?? ''}',
        uom = '${j['uom'] ?? ''}',
        expected = num.tryParse('${j['qty_expected']}') ?? 0,
        received = num.tryParse('${j['qty_received']}') ?? 0,
        status = '${j['status']}',
        errorText = j['error_text'] as String?;

  RecvLine._(this.id, this.no, this.itemId, this.sku, this.itemName, this.uom, this.expected, this.received, this.status,
      this.errorText);

  /// A known item no line of the receipt has: received as goods not on a receipt (Z90), not onto a line.
  RecvLine.unexpected(Map<String, dynamic> item)
      : id = 0,
        no = 0,
        itemId = item['item_id'] as int,
        sku = '${item['sku']}',
        itemName = '${item['name'] ?? ''}',
        uom = '${item['uom'] ?? ''}',
        expected = 0,
        received = 0,
        status = 'unexpected',
        errorText = null;

  /// The line after a receipt (or a take back) the server wrote: [received] is its new total.
  RecvLine withReceived(num received) =>
      RecvLine._(id, no, itemId, sku, itemName, uom, expected, received, status, errorText);

  final int id;
  final int no;
  final int? itemId;
  final String sku;
  final String itemName;
  final String uom;
  final num expected;
  final num received;
  final String status;
  final String? errorText;

  bool get usable => const ['open', 'partial', 'complete'].contains(status);

  bool get unexpected => status == 'unexpected';
}

enum RecvStage { place, item, qty, quarantine }

/// The receiving place (ramp) and the quarantine for damaged goods stay chosen for the next receipt.
int? _rampId;
String? _rampCode;
int? _quarId;
String? _quarCode;

@visibleForTesting
void forgetReceivingPlace() => _rampId = _rampCode = _quarId = _quarCode = null;

/// Receiving one receipt: the receiving place, then item and quantity (optionally into a tag, with a FIFO date).
/// More or less than expected is fine — the differences are confirmed when the receipt is closed.
class ReceiveOrderScreen extends StatefulWidget {
  const ReceiveOrderScreen({super.key, required this.orderId, required this.docNo});

  final int orderId;
  final String docNo;

  @override
  State<ReceiveOrderScreen> createState() => _ReceiveOrderScreenState();
}

class _ReceiveOrderScreenState extends State<ReceiveOrderScreen> with ScanListener, WorkSteps {
  List<RecvLine>? _lines;
  RecvStage _stage = _rampId == null ? RecvStage.place : RecvStage.item;
  RecvLine? _line;
  final _counted = <String>{}; // waiting steps in the totals of the last load
  String? _tag;
  bool _adopt = false; // _tag is a code of the label shape confirmed as a new label (A3)
  DateTime? _fifo;
  DateTime? _bestBefore; // expiry date from the package, per item (the line)
  bool _damaged = false; // this scan arrived damaged: into quarantine, on hold (Z67)
  bool _confirmAfterPlace = false; // the quarantine is scanned as part of confirming
  ({int stockId, int lineId, int? itemId, String qty, String sku, String uom})? _last; // last scan, can be taken back
  List<dynamic>? _differences; // close refused: lines with a difference to confirm
  bool _closing = false; // "close" is on the way: its answer takes the screen back to the list
  List<String> _ramps = const []; // receiving places and quarantines of the warehouse, named in the prompts
  List<String> _quarantines = const [];
  final _qty = TextEditingController();

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    watchRefusals(_doc, () => _load(quiet: true));
    if (_lines == null && !busy) _load();
  }

  @override
  void dispose() {
    _qty.dispose();
    super.dispose();
  }

  Future<Map<String, dynamic>> _get(String path, [Map<String, Object?> query = const {}]) =>
      withSession(context, (s) => s.api!.get(path, token: s.token, query: query));

  /// Loads the lines; false when they did not come ([quiet]: the caller says why, no red error).
  Future<bool> _load({bool quiet = false}) async {
    startBusy();
    try {
      final r = await loadDoc(_doc, () => _get('/v1/inbound-orders/${widget.orderId}'), again: () => _load(quiet: true));
      if (!mounted) return false;
      if (r['status'] != 'expected' && r['status'] != 'receiving') {
        // closed (or cancelled) meanwhile, e.g. the answer to "close" got lost and the list did not reload: every
        // receipt would be refused — back to the list (simulator S05). A close of this screen still on the way says
        // it itself ("is closed", not "was closed meanwhile"), and a screen already leaving does not pop the list too
        // (gate 9a41a2d, receive seeds 749970 750003)
        if (!_closing) _leave(GoneMeanwhile(t('recv.order_gone', {'no': widget.docNo})));
        return false;
      }
      learnCodes(_get, r['codes']); // B2: the codes of the receipt read without a call
      setState(() {
        // B2 offline: what this receipt still has in the queue of the device is received here, though the server has
        // not got it — after a reopen, "Refresh" or a restart the goods must not look not yet received (review run 254)
        final waiting = <int, num>{};
        _counted.clear();
        for (final q in waitingOf(_doc)) {
          _counted.add(q.step.id);
          final a = q.step.args;
          if (q.step.command == 'receive' && a['inbound_line_id'] is int) {
            waiting[a['inbound_line_id'] as int] = (waiting[a['inbound_line_id']] ?? 0) + (num.tryParse('${a['qty']}') ?? 0);
          }
        }
        _lines = [
          for (final x in r['lines'] as List)
            for (final l in [RecvLine.fromJson(x as Map<String, dynamic>)])
              waiting[l.id] == null ? l : l.withReceived(l.received + waiting[l.id]!),
        ];
        _ramps = [for (final x in r['receiving_places'] as List? ?? const []) '$x'];
        _quarantines = [for (final x in r['quarantine_places'] as List? ?? const []) '$x'];
        // Z92: the warehouse receives without a scanned place onto its receipt location (another place can be scanned)
        final rl = r['receipt_location'] as Map<String, dynamic>?;
        if (_rampId == null && rl != null) {
          _rampId = rl['location_id'] as int;
          _rampCode = '${rl['code']}';
          if (_stage == RecvStage.place) _stage = RecvStage.item;
        }
      });
      if (pending == null) _sayAway(); // else once the step on the way is done
      return true;
    } catch (e) {
      if (!quiet) fail(e);
      return false;
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  int? _saidAway; // the item of the last [_sayAway]

  /// Goods not on the receipt sent from this receipt before it was left are written ([Session.writtenAway]). The same
  /// item chosen meanwhile is let go: it is scanned again only by a person who has read this. [after]: what is said now.
  void _sayAway([String? after]) {
    final said = App.of(context).session.writtenAway.remove(_doc);
    if (said == null) return;
    for (final g in said) {
      _saidAway = g.itemId;
      if (_line?.unexpected == true && _line!.itemId == g.itemId) {
        _line = null;
        _tag = null;
        _stage = RecvStage.item;
      }
    }
    warn([?after, for (final g in said) g.text].join('\n'));
  }

  @override
  String? get chosenGoods => _line == null || _line!.unexpected ? null : 'inbound_line_id:${_line!.id}'; // else [_sayAway]

  @override
  void letGo() {
    _line = null;
    _tag = null;
    _damaged = false;
    _confirmAfterPlace = false;
    _stage = RecvStage.item;
  }

  /// The lines did not load (a lost answer when the receipt opened): only "Retry" makes sense (simulator S02).
  @override
  bool get canReload => (_lines == null || refusalUnread) && !busy;

  @override
  void onScan(Scan scan) {
    if (blocked) return;
    final code = scan.code.trim();
    if (_lines == null && (_stage == RecvStage.item || _stage == RecvStage.qty)) {
      fail(t('err.network')); // without the lines an item cannot be told: not "not on this receipt", "Retry" loads them
      return;
    }
    switch (_stage) {
      case RecvStage.place:
        guard(() => _scanPlace(code));
      case RecvStage.item || RecvStage.qty:
        guard(() => _scanGoods(code));
      case RecvStage.quarantine:
        guard(() => _scanQuarantine(code));
    }
  }

  /// Keypad: the received quantity and Enter = confirm (review v16 A2).
  @override
  void onKey(PadKey key) {
    if (!blocked && _stage == RecvStage.qty && _line != null) qtyKey(key, _qty, _confirm);
  }

  /// " (e.g. PRIJEM-1)" after a prompt, when the warehouse has such places.
  String _eg(List<String> codes) => codes.isEmpty ? '' : t('recv.eg', {'codes': codes.join(', ')});

  /// The server says what the code is (review v19 H1): one call per scan.
  Future<Scanned> _scan(String code, String context) => scanHere(_get, code, context: context);

  /// Not a place: an item scanned first is said so (pilot test 20.12.: an EAN at "scan the ramp" got "place … is
  /// not in the system").
  void _notAPlace(String code, Scanned s, String itemKey, List<String> places) {
    if (isWebLink(code)) return fail(t('scan.web_link'));
    if (s.matches.contains('item')) return fail(t(itemKey, {'eg': _eg(places)}));
    fail(t('pick.unknown_place', {'code': code.toUpperCase()}));
  }

  Future<void> _scanPlace(String code) async {
    final s = await _scan(code, 'place');
    if (s.kind != 'location') return _notAPlace(code, s, 'recv.item_at_place', _ramps);
    if (s.location!['kind'] == 'quarantine') return fail(t('recv.quarantine_at_place', {'eg': _eg(_ramps)}));
    _rampId = s.locationId;
    _rampCode = s.code;
    _stage = RecvStage.item;
    ok();
  }

  Future<void> _scanQuarantine(String code) async {
    final s = await _scan(code, 'place');
    if (s.kind != 'location') return _notAPlace(code, s, 'recv.item_at_quarantine', _quarantines);
    if (s.location!['kind'] != 'quarantine') {
      return fail('${t('ret.need_quarantine', {'code': s.code})}${_eg(_quarantines)}');
    }
    _quarId = s.locationId;
    _quarCode = s.code;
    if (_line == null) return; // let go meanwhile ([letGo])
    setState(() => _stage = RecvStage.qty);
    if (!_confirmAfterPlace) return ok(); // only the place changed
    _confirmAfterPlace = false;
    await _confirm();
  }

  /// The goods step: an item of the receipt; a tag only for the goods counted now.
  Future<void> _scanGoods(String code) async {
    final s = await _scan(code, 'item');
    if (!mounted) return;
    if (s.isTag) {
      if (_stage != RecvStage.qty) return fail(t('recv.tag_at_item'));
      if (s.kind == 'bad_tag') return fail(t('err.bad_tag'));
      setState(() {
        _tag = s.code;
        _adopt = false;
      });
      return ok();
    }
    // a code of the warehouse's label shape: in the count a new label after a yes (A3); in the item step it is not a
    // tag, so unknown goods can be captured as new goods (A20)
    if (s.adoptable && _stage == RecvStage.qty && _line != null) return unawaited(_adoptTag(s.code));
    final found = s.items; // the context "item": a code of an item is the item, not a place of the same code
    final ids = s.itemIds;
    final lines = (_lines ?? const <RecvLine>[]).where((l) => l.usable && ids.contains(l.itemId)).toList()
      ..sort((a, b) => (a.received >= a.expected ? 1 : 0).compareTo(b.received >= b.expected ? 1 : 0));
    if (lines.isNotEmpty) return _select(lines.first, bestBefore: s.bestBefore);
    if (found.isEmpty) return _unknownCode(code, s);
    // a known item the receipt does not have (Z90): put it aside as goods not on a receipt, the office pairs it
    final item = found.where((x) => x['is_active'] != false).firstOrNull;
    if (item == null || !mounted || !App.of(context).session.can('receive_unexpected')) {
      return fail(t('recv.not_on_order', {'code': code}));
    }
    unawaited(_askUnexpected(item)); // asked after the scan step, not under its busy bar
  }

  /// A code no item has (pilot test 20.12.: "item … is not on this receipt" for a made-up EAN, and nothing next):
  /// a place or a tag is said so; other goods are offered as new goods with photos, lying on the ramp.
  void _unknownCode(String code, Scanned s) {
    if (isWebLink(code)) return fail(t('scan.web_link'));
    if (s.kind == 'location') return fail(t('recv.place_at_item', {'code': s.code}));
    if (!App.of(context).session.can('capture_new_goods')) return fail(t('recv.unknown_code', {'code': code}));
    unawaited(_askNewGoods(code)); // asked after the scan step, not under its busy bar
  }

  Future<void> _askNewGoods(String code) async {
    final yes = await askYesNo(t('recv.new_goods_q', {'code': code}), icon: Icons.add_a_photo_outlined,
        detail: t('recv.new_goods_detail'), yes: t('recv.new_goods_yes'), no: t('recv.new_goods_no'));
    if (yes != true || !mounted) return;
    final ramp = _rampId == null ? null : (id: _rampId!, code: _rampCode!);
    final saved = await Navigator.push<Object>(
        context, stowRoute(context, (_) => NewGoodsScreen(barcode: code, place: ramp)));
    if (saved is String && mounted) ok(saved);
  }

  Future<void> _adoptTag(String code) async {
    final line = _line;
    if (!await askAdopt(code) || !mounted || _line != line || _stage != RecvStage.qty) return;
    setState(() {
      _tag = code;
      _adopt = true;
    });
    ok();
  }

  Future<void> _askUnexpected(Map<String, dynamic> item) async {
    _saidAway = null;
    final yes = await askYesNo(t('recv.unexpected_q', {'sku': item['sku'], 'name': item['name'] ?? ''}));
    if (yes != true || !mounted || _saidAway == item['item_id']) return; // written under the question: read it first
    _select(RecvLine.unexpected(item));
    setState(() {});
  }

  /// [bestBefore]: the expiry date read from the GS1 code of the package (#2 A11) — shown, the person may change it.
  void _select(RecvLine l, {DateTime? bestBefore}) {
    _line = l;
    _tag = null;
    _adopt = false;
    _bestBefore = bestBefore;
    _damaged = false;
    _qty.clear(); // count what came, do not confirm the paper
    _stage = RecvStage.qty;
    ok();
  }

  Future<void> _pickFifo() async {
    final now = DateTime.now();
    final d = await pickDate(context, _fifo ?? now, DateTime(now.year - 10), DateTime(now.year + 10));
    if (d != null && mounted) setState(() => _fifo = d);
  }

  Future<void> _pickBestBefore() async {
    final d = await pickBestBefore(context, _bestBefore);
    if (d != null && mounted) setState(() => _bestBefore = d);
  }

  Future<void> _confirm() async {
    final l = _line!;
    final q = parseQty(_qty.text);
    if (q == null) return fail(t('pick.bad_qty'));
    if (l.unexpected) {
      final before = App.of(context).session.writtenAway[_doc]?.where((g) => g.itemId == l.itemId).firstOrNull;
      if (before != null) { // written now, the receipt is still being read
        _sayAway();
        return fail(t('offline.older_written', {'label': before.label}));
      }
      return _send(
        WorkStep('receive_unexpected', {
          'item_id': l.itemId,
          'qty': qtyText(q),
          'location_id': _rampId,
          'tag_code': ?_tag,
          if (_tag != null && _adopt) 'adopt': true,
          'inbound_order_id': widget.orderId, // a hint for the office: the goods came with this receipt
        }),
      );
    }
    if (_damaged && _quarId == null) {
      _confirmAfterPlace = true;
      setState(() => _stage = RecvStage.quarantine);
      return ok();
    }
    await _send(
      WorkStep('receive', {
        'inbound_line_id': l.id,
        'qty': qtyText(q),
        'location_id': _damaged ? _quarId : _rampId,
        if (_damaged) 'condition': 'damaged',
        'tag_code': ?_tag,
        if (_tag != null && _adopt) 'adopt': true,
        if (_fifo != null) 'fifo_date': isoDate(_fifo!),
        if (_bestBefore != null) 'best_before': isoDate(_bestBefore!),
      }, item: l.itemId),
    );
  }

  Future<void> _undo() async {
    final last = _last!;
    final yes = await askYesNo(t('recv.undo_q', {'qty': last.qty, 'uom': last.uom, 'sku': last.sku}));
    if (yes != true || !mounted) return;
    await _send(WorkStep('correct_receipt', {'stock_id': last.stockId, 'qty': last.qty, 'reason': 'scan_error'},
        item: last.itemId));
  }

  /// Back to the list with [result] — once: a reload that finds the receipt closed and the answer to "close" can both
  /// come while the screen is already leaving, and a second pop would close the list as well.
  void _leave(Object result) {
    if (ModalRoute.of(context)?.isCurrent ?? false) Navigator.pop(context, result);
  }

  Future<void> _close({bool confirmed = false}) async {
    _closing = true;
    try {
      await _send(WorkStep('close_receipt', {'order_id': widget.orderId, if (confirmed) 'confirm_discrepancies': true}));
    } finally {
      _closing = false;
    }
    final diff = _differences;
    if (diff == null || !mounted) return;
    _differences = null;
    final byNo = {for (final l in _lines ?? const <RecvLine>[]) l.no: l};
    final yes = await askYesNo(t('recv.diff_q'),
        detail: receiptDiffText(t, diff, (no) => byNo[no]?.sku ?? '$no'));
    if (yes == true && mounted) await _close(confirmed: true);
  }

  @override
  Future<void> onRejected(ApiException e) async {
    if (e.code == 'discrepancies' && e.data is Map) {
      _differences = (e.data as Map)['lines'] as List?;
      error = null; // the question explains it
    }
    if (e.code == 'quarantine_required') _quarId = _quarCode = null; // the place is no longer a quarantine
    if (e.code == 'bad_state') {
      _closing = false; // a refused close is not on the way any more
      await _load(quiet: true); // the receipt closed meanwhile goes back to the list
    }
  }

  /// The line as the list has it now: [_line] stays as it was scanned, a load that came since (a waiting step refused)
  /// changed only the list. Goods not on the receipt are not in the list.
  RecvLine _now(RecvLine l) => _lines?.where((x) => x.id == l.id).firstOrNull ?? l;

  /// B2 offline: the steps of this receipt in the queue of the device.
  String get _doc => 'receipt:${widget.orderId}';

  Future<void> _send(WorkStep step) async {
    Map<String, dynamic>? r;
    final session = App.of(context).session, words = t; // also for an answer that comes after the screen was left
    // design 20, 4.1: a line received is foretold (its new total); adopting a new tag code, an undo (it needs the
    // stock row the server answered) and closing need the server — they go after the queue of the receipt
    final foretold = step.command == 'receive' && step.args['adopt'] != true;
    final label = '${formatQty('${step.args['qty']}')} ${_line?.uom ?? ''} · ${_line?.sku ?? ''} · ${widget.docNo}';
    await guard(() async => r = switch (step.command) {
          _ when foretold => await runQueued(step, _doc, label: label),
          'receive' => await runAfterQueue(step, _doc, label: label),
          'correct_receipt' => await runAfterQueue(step, _doc,
              label: '−${formatQty('${step.args['qty']}')} ${_last?.uom ?? ''} · ${_last?.sku ?? ''} · ${widget.docNo}'),
          'close_receipt' => await runAfterQueue(step, _doc),
          _ => await run(step, label: label, of: _doc),
        });
    if (r == null) {
      // an older step did it already: one more press of Confirm would do it twice, the goods are scanned again
      if (heldBack != null && mounted && _stage == RecvStage.qty) {
        setState(letGo);
      }
      return;
    }
    final res = r!;
    if (!mounted) {
      if (step.command == 'receive_unexpected') {
        (session.writtenAway[_doc] ??= []).add((itemId: _line?.itemId, label: label, text: _unexpectedDone(words, step, res)));
      }
      return;
    }
    final kept = res['queued'] == true;
    switch (step.command) {
      case 'close_receipt':
        _leave('${t('recv.closed', {'no': widget.docNo})}. ${t('recv.closed_next')}');
        return;
      case 'receive':
        final l = _line!;
        final qty = '${step.args['qty']}';
        // the total of the list, not of the line as it was scanned: a waiting step may have been refused since, and a
        // load that came meanwhile may count this step already (receive monkey with outages, seed 179624)
        final now = _now(l);
        final total = kept
            ? now.received + (_counted.contains(step.id) || isRead(step) ? 0 : num.parse(qty))
            : num.parse('${res['qty_received']}');
        // a line kept in the queue has no stock row yet: no undo until the server has it
        _last = kept
            ? null
            : (stockId: res['stock_id'] as int, lineId: l.id, itemId: l.itemId, qty: qty, sku: l.sku, uom: l.uom);
        var text = t('recv.received', {
          'qty': qty, 'uom': l.uom, 'sku': l.sku,
          'total': qtyText(total), 'expected': qtyText(l.expected),
        });
        if (total > l.expected) text = '$text ${t('recv.over', {'n': qtyText((total - l.expected))})}';
        if (step.args['condition'] == 'damaged') {
          text = '$text ${t('recv.damaged_done', {'place': _quarCode, 'ramp': _rampCode})}';
        }
        await _reloadThen(text, l.id, total);
      case 'receive_unexpected':
        await _reloadThen(_unexpectedDone(words, step, res), null, null);
      case 'correct_receipt':
        final lineId = _last?.lineId;
        _last = null;
        await _reloadThen(t('recv.undone'), lineId, num.tryParse('${res['qty_received']}'));
    }
  }

  String _unexpectedDone(T t, WorkStep step, Map<String, dynamic> res) => t(
      res['status'] == 'waiting' ? 'ng.unexpected_waiting' : 'ng.unexpected_received',
      {'qty': '${step.args['qty']}', 'sku': _line?.sku, 'place': _rampCode, 'no': res['receipt_no']});

  /// The step is written: its line takes the new total from the answer, the receipt is not loaded again — a truck
  /// of 1 500 lines would come over LTE after every scan (pilot test 20.12.); "Refresh" loads what colleagues received.
  /// Nothing can be lost after a written step, so it cannot look as if nothing was received (simulator S03).
  Future<void> _reloadThen(String text, int? lineId, num? total) async {
    setState(() {
      _line = null;
      _tag = null;
      _damaged = false;
      _stage = RecvStage.item;
      if (lineId != null && total != null) {
        _lines = [for (final l in _lines ?? const <RecvLine>[]) l.id == lineId ? l.withReceived(total) : l];
      }
    });
    ok(text);
    _sayAway(text);
  }

  /// Lines still to receive first (in line order), then the received ones, then those that cannot be received.
  List<RecvLine> _sorted(List<RecvLine> lines) {
    int rank(RecvLine l) => !l.usable ? 2 : (l.received < l.expected ? 0 : 1);
    return [...lines]..sort((a, b) {
        final r = rank(a).compareTo(rank(b));
        return r != 0 ? r : a.no.compareTo(b.no);
      });
  }

  @override
  Future<void> retry() async {
    final step = pending;
    if (step != null) return _send(step);
    if ((_lines == null || refusalUnread) && await _load() && mounted) setState(() => error = null);
  }

  String _prompt() => switch (_stage) {
        RecvStage.place => '${t('recv.scan_place')}${_eg(_ramps)}',
        RecvStage.item => t('recv.scan_item'),
        RecvStage.qty => t('recv.enter_qty'),
        RecvStage.quarantine => '${t('recv.scan_quarantine')}${_eg(_quarantines)}',
      };

  /// What receiving is and what it is not (pilot test 20.12.: "I did not understand what I am doing").
  Future<void> _help() => showDialog<void>(
        context: context,
        builder: (c) => AlertDialog(
          title: Text(t('recv.help_title')),
          content: SingleChildScrollView(
              child: Text(t('recv.help'), key: const Key('recv.help.text'), style: const TextStyle(fontSize: 17))),
          actions: [TextButton(onPressed: () => Navigator.pop(c), child: Text(t('common.ok')))],
        ),
      );

  ScanBar _scanBar() => switch (_stage) {
        RecvStage.place => ScanBar(prompt: _prompt(), kind: ScanKind.location, title: t('recv.l.place')),
        RecvStage.item => ScanBar(prompt: _prompt(), kind: ScanKind.article, title: t('recv.lines_title')),
        RecvStage.qty => ScanBar(prompt: _prompt(), kind: ScanKind.count, title: _line?.sku ?? '',
            hint: t('recv.hint_qty')),
        RecvStage.quarantine =>
          ScanBar(prompt: _prompt(), kind: ScanKind.location, title: t('ret.l.quarantine')),
      };

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final line = _line;
    final can = App.of(context).session.can;
    return WorkScaffold(
      title: t('recv.title'),
      docNo: widget.docNo,
      busy: busy,
      error: error,
      actions: [
        IconButton(key: const Key('recv.refresh'), tooltip: t('common.refresh'), icon: const Icon(Icons.refresh),
            onPressed: blocked ? null : () => guard(_load)),
        IconButton(key: const Key('recv.help'), tooltip: t('recv.help_title'), icon: const Icon(Icons.help_outline),
            onPressed: _help),
      ],
      strip: _stage == RecvStage.quarantine
          ? InfoStrip(
              icon: Icons.heart_broken_outlined,
              iconColor: context.stowColors.warn,
              child: Text(t('recv.strip_quarantine', {'ramp': _rampCode ?? ''}),
                  key: const Key('recv.strip.quarantine'),
                  style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w700)),
            )
          : _rampCode != null && _stage != RecvStage.place
          ? InfoStrip(
              icon: Icons.shelves,
              iconColor: context.stowColors.locationText,
              actions: [
                OutlinedButton(
                  style: stripButton,
                  onPressed: blocked ? null : () => setState(() => _stage = RecvStage.place),
                  child: Text(t('recv.change_place')),
                ),
              ],
              child: Text(t('recv.place', {'place': _rampCode}),
                  key: const Key('recv.place'), style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w700)),
            )
          : null,
      messages: messages(theme),
      scanBar: _scanBar(),
      body: _body(line),
      secondary: [
        if (_stage == RecvStage.qty || _stage == RecvStage.quarantine)
          OutlinedButton.icon(
            key: const Key('recv.cancel'),
            onPressed: blocked ? null : () => setState(() {
              if (_stage == RecvStage.quarantine) { // back to the quantity, still damaged
                _stage = RecvStage.qty;
                _confirmAfterPlace = false;
                return;
              }
              _line = null;
              _tag = null;
              _damaged = false;
              _stage = RecvStage.item;
            }),
            icon: const Icon(Icons.close),
            label: Text(t('put.cancel')),
          ),
        if (_last != null && _stage == RecvStage.item && can('correct_receipt'))
          OutlinedButton.icon(
            key: const Key('recv.undo'),
            onPressed: blocked ? null : _undo,
            icon: const Icon(Icons.undo),
            label: Text(t('recv.undo_short')),
          ),
        if (_lines != null && can('close_receipt') && _stage != RecvStage.qty)
          OutlinedButton.icon(
            key: const Key('recv.close'),
            onPressed: blocked ? null : _close,
            icon: const Icon(Icons.inventory),
            label: Text(t('recv.close_short')),
          ),
      ],
      primary: _stage == RecvStage.qty && line != null
          ? FilledButton.icon(
              key: const Key('recv.confirm'),
              onPressed: blocked ? null : _confirm,
              icon: const Icon(Icons.check),
              label: ListenableBuilder(
                listenable: _qty,
                builder: (_, _) => Text(
                    '${t('put.confirm').toUpperCase()} ${_qty.text} ${_qty.text.isEmpty ? '' : line.uom}'.trim(),
                    overflow: TextOverflow.ellipsis),
              ),
            )
          : null,
    );
  }

  /// Built lazily: only the tiles on the screen exist, also for a receipt of 1 500 lines.
  Widget _body(RecvLine? line) {
    final lines = _lines == null ? const <RecvLine>[] : _sorted(_lines!);
    final left = lines.where((l) => l.usable && l.received < l.expected).length;
    final head = <Widget>[
      if (_stage == RecvStage.place)
        TaskCard(padding: const EdgeInsets.all(14), children: [
          Text(t('recv.place_hint'), key: const Key('recv.place_hint'), style: const TextStyle(fontSize: 16)),
        ]),
      if (_stage == RecvStage.quarantine) _quarantineCard(),
      if ((_stage == RecvStage.qty || _stage == RecvStage.quarantine) && line != null) _entry(_now(line)),
      if (_lines != null) ...[
        const SizedBox(height: 16),
        FieldLabel(t('recv.lines_left', {'n': left, 'of': lines.length}), key: const Key('recv.lines_left')),
        const SizedBox(height: 8),
      ],
    ];
    return ListView.builder(
      padding: const EdgeInsets.all(StowSizes.screenPadding),
      itemCount: head.length + lines.length,
      itemBuilder: (_, i) => i < head.length ? head[i] : _lineTile(lines[i - head.length]),
    );
  }

  Widget _lineTile(RecvLine l) {
    final c = context.stowColors;
    final muted = Theme.of(context).colorScheme.onSurfaceVariant;
    final done = l.received >= l.expected && l.expected > 0;
    final over = l.received - l.expected;
    final current = _line?.id == l.id;
    return Opacity(
      key: Key('recv.line.${l.id}'),
      opacity: l.usable ? 1 : 0.6,
      child: ListCard(
        leading: Icon(
            !l.usable ? Icons.block : (current ? Icons.arrow_circle_right : (done ? Icons.check_circle : Icons.radio_button_unchecked)),
            size: 28,
            color: !l.usable ? c.error : (done ? c.done : muted)),
        trailing: CountOf(value: qtyText(l.received), of: '${qtyText(l.expected)} ${l.uom}'),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text(l.sku, style: monoStyle(context, 18, context.stowColors.articleText)),
          Text(l.itemName, maxLines: 1, overflow: TextOverflow.ellipsis, style: const TextStyle(fontSize: 15)),
          if (!l.usable) Text(l.errorText ?? l.status, style: TextStyle(fontSize: 14, color: c.error)),
          if (l.usable && over > 0)
            Text(t('recv.over_short', {'n': qtyText(over)}),
                style: TextStyle(fontSize: 14, fontWeight: FontWeight.w700, color: c.warn)),
          // a started line with pieces missing; an untouched one (0 of 6) is plain "still to do"
          if (l.usable && over < 0 && l.received > 0)
            Text(t('recv.short_short', {'n': qtyText(-over)}),
                key: Key('recv.short.${l.id}'),
                style: TextStyle(fontSize: 14, fontWeight: FontWeight.w700, color: c.error)),
        ]),
      ),
    );
  }

  /// The damaged piece goes somewhere else than the ramp: said in words, with the quarantine to scan.
  Widget _quarantineCard() {
    final c = context.stowColors;
    return TaskCard(padding: const EdgeInsets.all(14), children: [
      Row(children: [
        Icon(Icons.heart_broken, size: 30, color: c.warn),
        const SizedBox(width: 10),
        Expanded(
          child: Text(t('recv.quarantine_title'), key: const Key('recv.quarantine.title'),
              style: TextStyle(fontSize: 20, fontWeight: FontWeight.w800, color: c.warn)),
        ),
      ]),
      const SizedBox(height: 6),
      Text(t('recv.quarantine_hint', {'ramp': _rampCode ?? ''}), style: const TextStyle(fontSize: 16)),
      if (_quarantines.isNotEmpty) ...[
        const SizedBox(height: 6),
        Text(_quarantines.join(', '), key: const Key('recv.quarantine.places'),
            style: monoStyle(context, 24, c.locationText)),
      ],
    ]);
  }

  Widget _entry(RecvLine l) {
    final c = context.stowColors;
    return TaskCard(children: [
      Row(children: [
        Icon(Icons.check_circle, size: 30, color: c.done),
        const SizedBox(width: 10),
        Expanded(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(l.sku, key: const Key('recv.sku'), style: monoStyle(context, 26, context.stowColors.articleText)),
            Text(l.itemName, style: const TextStyle(fontSize: 18)),
          ]),
        ),
      ]),
      const SizedBox(height: 6),
      if (l.unexpected)
        Text(t('recv.unexpected_note'), key: const Key('recv.unexpected'),
            style: TextStyle(fontSize: 16, fontWeight: FontWeight.w700, color: c.warn))
      else
        Text(t('recv.so_far', {
          'received': qtyText(l.received), 'expected': qtyText(l.expected), 'uom': l.uom,
        }), key: const Key('recv.so_far'), style: const TextStyle(fontSize: 16)),
      if (_tag != null) checkLine(true, t('put.new_tag', {'tag': _tag})),
      const SizedBox(height: 12),
      QtyField(controller: _qty, uom: l.uom, fieldKey: const Key('recv.qty')),
      if (!l.unexpected) ..._lineExtras(),
    ]);
  }

  /// Damaged, FIFO date and expiry: only for a line of the receipt (goods not on a receipt wait blocked anyway).
  List<Widget> _lineExtras() {
    return [
      const SizedBox(height: 10),
      SizedBox(
        height: 56,
        width: double.infinity,
        child: _damaged
            ? InkWell(
                key: const Key('recv.damaged'),
                onTap: blocked ? null : () => setState(() => _damaged = false),
                child: const DamagedPill(expand: true),
              )
            : OutlinedButton.icon(
                key: const Key('recv.damaged'),
                onPressed: blocked ? null : () => setState(() => _damaged = true),
                icon: const Icon(Icons.heart_broken_outlined),
                label: Text(t('ret.cond.damaged')),
              ),
      ),
      if (_damaged)
        Padding(
          padding: const EdgeInsets.only(top: 6),
          child: Text(
              _quarCode != null
                  ? t('recv.damaged_note_known', {'place': _quarCode, 'ramp': _rampCode ?? ''})
                  : t('recv.damaged_note', {'ramp': _rampCode ?? ''}),
              key: const Key('recv.damaged.note'),
              style: TextStyle(fontSize: 15, fontWeight: FontWeight.w700, color: context.stowColors.warn)),
        ),
      if (_damaged && _quarCode != null)
        Align(
          alignment: Alignment.centerLeft,
          child: TextButton.icon(
            key: const Key('recv.quarantine'),
            icon: const Icon(Icons.shelves),
            onPressed: blocked ? null : () => setState(() => _stage = RecvStage.quarantine),
            label: Text(t('recv.change_quarantine')),
          ),
        ),
      const SizedBox(height: 8),
      Align(
        alignment: Alignment.centerLeft,
        child: TextButton.icon(
          key: const Key('recv.fifo'),
          icon: const Icon(Icons.event),
          onPressed: blocked ? null : _pickFifo,
          label: Text(_fifo == null ? t('recv.fifo') : t('recv.fifo_set', {'date': isoDate(_fifo!)})),
        ),
      ),
      Align(
        alignment: Alignment.centerLeft,
        child: TextButton.icon(
          key: const Key('recv.best_before'),
          icon: const Icon(Icons.hourglass_bottom),
          onPressed: blocked ? null : _pickBestBefore,
          label: Text(_bestBefore == null
              ? t('lot.best_before')
              : t('lot.best_before_set', {'date': isoDate(_bestBefore!)})),
        ),
      ),
    ];
  }
}
