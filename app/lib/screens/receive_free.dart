import 'package:flutter/material.dart';

import '../app_scope.dart';
import '../code_kind.dart';
import '../scan.dart';
import '../steps.dart';
import '../theme/stow_theme.dart';
import '../widgets/line_draft.dart';
import '../widgets/scan_bar.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';

enum FreeStage { place, item, qty }

typedef FreeLine = ({
  int locationId, String place, int itemId, String sku, String uom, String qty, bool perPiece, String? tag,
});

/// Receipt without a document in a warehouse without an ERP (receive_free, Z70): place – item – count for every
/// line, the supplier and the delivery note, and one step that receives all lines or none. An item kept on tags
/// is received piece by piece: every piece gets its own new tag, the codes come back for printing. Another item
/// may go whole into one printed tag scanned at the count.
class ReceiveFreeScreen extends StatefulWidget {
  const ReceiveFreeScreen({super.key});

  @override
  State<ReceiveFreeScreen> createState() => _ReceiveFreeScreenState();
}

class _ReceiveFreeScreenState extends State<ReceiveFreeScreen> with ScanListener, WorkSteps, LineDraft {
  FreeStage _stage = FreeStage.place;
  ({int id, String code, int warehouseId})? _place;
  Map<String, dynamic>? _item;
  String? _tag;
  final List<FreeLine> _lines = [];
  List<String> _newTags = const [];
  final _qty = TextEditingController();
  final _supplier = TextEditingController();
  final _note = TextEditingController();

  @override
  void initState() {
    super.initState();
    _supplier.addListener(_fieldsChanged);
    _note.addListener(_fieldsChanged);
    WidgetsBinding.instance.addPostFrameCallback((_) {
      final p = _receiptPlace();
      if (p != null && _place == null) {
        setState(() {
          _place = p;
          _stage = FreeStage.item;
        });
      }
      offerDraft();
    });
  }

  /// Z92: the receipt location of the warehouse (setting receipt_location) — goods go there without a scanned place;
  /// another place can still be scanned. With more warehouses the place says which one, so it is scanned.
  ({int id, String code, int warehouseId})? _receiptPlace() {
    final all = App.of(context).session.receiptLocations;
    return all.length == 1 ? all.single : null;
  }

  String _kept = '';

  void _fieldsChanged() {
    final now = '${_supplier.text}\u0000${_note.text}';
    if (now == _kept) return;
    _kept = now;
    if (_lines.isNotEmpty) keepDraft();
  }

  @override
  String get draftName => 'receive_free';

  @override
  Map<String, Object?>? draftNow() => _lines.isEmpty
      ? null
      : {
          'place': _place == null ? null : {'id': _place!.id, 'code': _place!.code, 'warehouse_id': _place!.warehouseId},
          'lines': [
            for (final l in _lines)
              {'location_id': l.locationId, 'place': l.place, 'item_id': l.itemId, 'sku': l.sku, 'uom': l.uom,
                'qty': l.qty, 'per_piece': l.perPiece, 'tag': l.tag},
          ],
          'supplier': _supplier.text,
          'note': _note.text,
        };

  @override
  void restoreDraft(Map<String, dynamic> d) {
    final p = d['place'];
    _place = p is Map ? (id: p['id'] as int, code: '${p['code']}', warehouseId: p['warehouse_id'] as int? ?? 1) : null;
    _lines
      ..clear()
      ..addAll([
        for (final l in (d['lines'] as List).cast<Map<String, dynamic>>())
          (
            locationId: l['location_id'] as int, place: '${l['place']}', itemId: l['item_id'] as int, sku: '${l['sku']}',
            uom: '${l['uom'] ?? ''}', qty: '${l['qty']}', perPiece: l['per_piece'] == true, tag: l['tag'] as String?,
          ),
      ]);
    _supplier.text = '${d['supplier'] ?? ''}';
    _note.text = '${d['note'] ?? ''}';
    _item = null;
    _tag = null;
    _stage = _place == null ? FreeStage.place : FreeStage.item;
  }

  @override
  void dispose() {
    _qty.dispose();
    _supplier.dispose();
    _note.dispose();
    super.dispose();
  }

  Future<Map<String, dynamic>> _get(String path, [Map<String, Object?> query = const {}]) =>
      withSession(context, (s) => s.api!.get(path, token: s.token, query: query));

  bool get _perPiece => _item?['tag_tracked'] == true;

  @override
  Future<void> retry() async {
    final step = pending;
    if (step != null) await _send(step);
  }

  @override
  void onScan(Scan scan) {
    if (blocked) return;
    // the work goes on from the scan: the keypad types the count again, not the supplier typed before
    FocusManager.instance.primaryFocus?.unfocus();
    final code = scan.code.trim();
    guard(() => _stage == FreeStage.place ? _scanPlace(code) : _scanGoods(code));
  }

  /// The server says what the code is (review v19 H1).
  Future<Scanned> _scan(String code, String context) =>
      scanCode(_get, code, context: context, warehouseId: _place?.warehouseId);

  /// The goods step: an item; a tag only for the goods counted now (not before an item, not for a piece-tracked item).
  Future<void> _scanGoods(String code) async {
    final s = await _scan(code, 'item');
    if (s.kind == 'item') return _setItem(s.items.first);
    if (!s.isTag) return fail(isWebLink(code) ? t('scan.web_link') : t('ret.unknown_item', {'code': code}));
    if (_stage != FreeStage.qty) return fail(t('rcf.item_first'));
    if (s.kind == 'bad_tag') return fail(t('err.bad_tag'));
    if (_perPiece) return fail(t('rcf.pieces'));
    setState(() => _tag = s.code);
    ok();
  }

  /// Keypad: the quantity and Enter = add the line.
  @override
  void onKey(PadKey key) {
    if (blocked || _stage != FreeStage.qty || _item == null) return;
    qtyKey(key, _qty, () async => _add());
  }

  Future<void> _scanPlace(String code) async {
    final s = await _scan(code, 'place');
    final loc = s.kind == 'location' ? s.location! : null;
    if (loc == null) return fail(t('pick.unknown_place', {'code': code.toUpperCase()}));
    setState(() {
      _place = (id: loc['location_id'] as int, code: s.code, warehouseId: loc['warehouse_id'] as int? ?? 1);
      _item = null;
      _stage = FreeStage.item;
      _newTags = const [];
    });
    ok();
  }

  void _setItem(Map<String, dynamic> item) {
    _qty.clear();
    setState(() {
      _item = item;
      _tag = null;
      _stage = FreeStage.qty;
      _newTags = const [];
    });
    ok();
  }

  Future<void> _add() async {
    final q = parseQty(_qty.text);
    if (q == null) return fail(t('pick.bad_qty'));
    if (_perPiece && q != q.roundToDouble()) return fail(t('rcf.whole'));
    final item = _item!;
    final FreeLine line = (
      locationId: _place!.id, place: _place!.code, itemId: item['item_id'] as int, sku: '${item['sku']}',
      uom: '${item['uom'] ?? ''}', qty: qtyText(q), perPiece: _perPiece, tag: _tag,
    );
    // one step takes at most 100 lines: the person may send these first, this line then starts the next list
    // (review v17 S4, v18 M3)
    if (_lines.length >= maxStepLines) {
      final send = await askYesNo(t('lines.full_q', {'max': '$maxStepLines'}),
          detail: t('lines.full_detail'), yes: t('lines.full_send'), no: t('lines.full_wait'));
      if (send == true && mounted) await _receive(ask: false, carry: line);
      return;
    }
    setState(() {
      _lines.add(line);
      _item = null;
      _tag = null;
      _stage = FreeStage.item; // the next item usually goes to the same place
    });
    keepDraft();
    ok();
  }

  Future<void> _receive({bool ask = true, FreeLine? carry}) async {
    if (ask) {
      final yes = await askYesNo(t('rcf.send_q', {'n': t.n('iss.lines', _lines.length)}));
      if (yes != true || !mounted) return;
    }
    final supplier = _supplier.text.trim(), note = _note.text.trim();
    await _send(WorkStep('receive_free', {
      'warehouse_id': _place!.warehouseId,
      'receipt_lines': [
        for (final l in _lines)
          {'item_id': l.itemId, 'qty': l.qty, 'location_id': l.locationId, 'tag_code': ?l.tag},
      ],
      if (supplier.isNotEmpty) 'supplier': supplier,
      if (note.isNotEmpty) 'delivery_note': note,
    }), carry: carry);
  }

  /// [carry]: the line that did not fit into the sent ones — after the answer it is the first line of the next list,
  /// with the same supplier and delivery note at the same place.
  Future<void> _send(WorkStep step, {FreeLine? carry}) async {
    Map<String, dynamic>? r;
    dropDraft(); // the lines are in the step now: a step without an answer is kept by the session with its id
    await guard(() async => r = await run(step));
    if (!mounted) return;
    if (r == null) {
      if (pending == null && _lines.isNotEmpty) keepDraft(); // refused: the lines are still only on the reader
      return;
    }
    setState(() {
      _lines.clear();
      _item = null;
      _tag = null;
      _newTags = [for (final c in r!['tags'] as List? ?? const []) '$c'];
      if (carry != null) {
        _lines.add(carry);
        _stage = FreeStage.item;
      } else {
        _supplier.clear();
        _note.clear();
        _place = _receiptPlace();
        _stage = _place == null ? FreeStage.place : FreeStage.item;
      }
    });
    if (carry != null) keepDraft();
    ok([t('rcf.done', {'no': r!['erp_doc_no']}), if (carry != null) t('lines.next_kept', {'sku': carry.sku})].join(' '));
  }

  /// Back / system Back with collected lines: they are only on the reader, so they are dropped on purpose or kept
  /// (systematic flow test: Back dropped them without a word).
  Future<void> _leave() async {
    final drop = await askYesNo(t('iss.leave_q', {'n': t.n('iss.lines', _lines.length)}), icon: Icons.delete_outline,
        careful: true, detail: t('rcf.leave_detail'), yes: t('iss.leave_yes'), no: t('iss.leave_no'));
    if (drop != true || !mounted) return;
    setState(_lines.clear);
    dropDraft();
    Navigator.pop(context);
  }

  ScanBar _scanBar() => switch (_stage) {
        FreeStage.place => ScanBar(prompt: t('rcf.scan_place'), kind: ScanKind.location),
        FreeStage.item => ScanBar(prompt: t('iss.scan_item'), kind: ScanKind.article),
        FreeStage.qty => ScanBar(prompt: t('iss.qty'), kind: ScanKind.count, label: t('scan.l.count'), title: t('iss.qty')),
      };

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final muted = theme.colorScheme.onSurfaceVariant;
    final item = _item;
    return PopScope(
      canPop: _lines.isEmpty,
      onPopInvokedWithResult: (didPop, _) {
        if (!didPop && !blocked) _leave();
      },
      child: WorkScaffold(
      title: t('rcf.title'),
      busy: busy,
      error: error,
      messages: messages(theme),
      strip: _place != null && _stage != FreeStage.place
          ? InfoStrip(
              icon: Icons.shelves,
              iconColor: context.stowColors.locationText,
              actions: [
                OutlinedButton(
                  key: const Key('rcf.other_place'),
                  style: stripButton,
                  onPressed: blocked ? null : () => setState(() => _stage = FreeStage.place),
                  child: Text(t('iss.other_place')),
                ),
              ],
              child: Text(_place!.code, key: const Key('rcf.place'), style: monoStyle(context, 20, context.stowColors.locationText)),
            )
          : null,
      scanBar: _scanBar(),
      body: ListView(
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: [
          if (_newTags.isNotEmpty)
            TaskCard(padding: const EdgeInsets.all(14), children: [
              FieldLabel(t('rcf.new_tags', {'n': '${_newTags.length}'})),
              const SizedBox(height: 6),
              SelectableText(_newTags.join('  '), key: const Key('rcf.tags'),
                  style: monoStyle(context, 18, context.stowColors.locationText)),
            ]),
          if (item != null && _stage == FreeStage.qty)
            TaskCard(padding: const EdgeInsets.all(14), children: [
              Text('${item['sku']}', key: const Key('rcf.sku'), style: monoStyle(context, 22, context.stowColors.articleText)),
              Text('${item['name'] ?? ''}', style: const TextStyle(fontSize: 16)),
              const SizedBox(height: 10),
              QtyField(controller: _qty, uom: '${item['uom'] ?? ''}', fieldKey: const Key('rcf.qty'), small: true),
              const SizedBox(height: 8),
              Text(_perPiece ? t('rcf.per_piece') : (_tag == null ? t('rcf.tag_optional') : t('rcf.tag', {'code': _tag!})),
                  key: const Key('rcf.how'), style: TextStyle(fontSize: 15, color: muted)),
            ]),
          const SizedBox(height: 12),
          if (_lines.isNotEmpty) ListHeader(linesOfMax(t, _lines.length)),
          for (final (i, l) in _lines.indexed)
            ListCard(
              key: Key('rcf.line.$i'),
              trailing: Row(mainAxisSize: MainAxisSize.min, children: [
                CountOf(value: l.qty, label: l.uom),
                IconButton(
                  key: Key('rcf.remove.$i'),
                  tooltip: t('iss.remove'),
                  onPressed: blocked
                      ? null
                      : () {
                          setState(() => _lines.removeAt(i));
                          keepDraft();
                        },
                  icon: const Icon(Icons.delete_outline),
                ),
              ]),
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(l.sku, style: monoStyle(context, 18, context.stowColors.articleText)),
                Text([l.place, if (l.perPiece) t('rcf.per_piece_short'), ?l.tag].join(' · '),
                    style: TextStyle(fontSize: 15, color: muted)),
              ]),
            ),
          if (_lines.isNotEmpty) ...[
            ScanThrough( // a scan still reaches the screen while the field has focus
              controller: _supplier,
              child: TextField(
                key: const Key('rcf.supplier'),
                controller: _supplier,
                maxLength: 100,
                decoration: InputDecoration(labelText: t('rcf.supplier'), counterText: ''),
              ),
            ),
            ScanThrough(
              controller: _note,
              child: TextField(
                key: const Key('rcf.delivery_note'),
                controller: _note,
                maxLength: 40,
                decoration: InputDecoration(labelText: t('rcf.delivery_note'), counterText: ''),
              ),
            ),
          ],
        ],
      ),
      primary: _stage == FreeStage.qty
          ? FilledButton.icon(
              key: const Key('rcf.add'),
              onPressed: blocked ? null : _add,
              icon: const Icon(Icons.add),
              label: Text(t('iss.add').toUpperCase()),
            )
          : (_lines.isNotEmpty
              ? FilledButton.icon(
                  key: const Key('rcf.send'),
                  onPressed: blocked ? null : _receive,
                  icon: const Icon(Icons.move_to_inbox),
                  label: Text('${t('rcf.send').toUpperCase()} · ${t.n('iss.lines', _lines.length)}',
                      overflow: TextOverflow.ellipsis),
                )
              : null),
      ),
    );
  }
}
