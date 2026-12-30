import 'dart:async';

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
  int locationId,
  String place,
  int itemId,
  String sku,
  String uom,
  String qty,
  bool perPiece,
  String? tag,
  bool adopt, // tag is a code of the label shape confirmed as a new label (AI review v19 #2 A3)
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
  bool _adopt = false;

  /// One step takes the first [maxStepLines]; a line over the limit waits behind them in the same list, so the person sees
  /// it, and starts the next one (AI review v19 V12, capability review 492).
  final List<FreeLine> _lines = [];
  String? _stepId; // the step the first lines are being sent in: once it is kept, the draft keeps only those behind them

  /// Why the last send of these lines was held back (an older step may be this work, capability review 444): the lines
  /// stay, so the next send asks with these words, never with the usual question alone.
  String? _held;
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
    final s = App.of(context).session;
    final all = s.receiptLocations;
    // review v19 V11: one ramp of two warehouses is not the ramp of the goods in hand
    return all.length == 1 && (s.warehouses ?? 1) <= 1 ? all.single : null;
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

  static Map<String, Object?> _lineJson(FreeLine l) => {
        'location_id': l.locationId,
        'place': l.place,
        'item_id': l.itemId,
        'sku': l.sku,
        'uom': l.uom,
        'qty': l.qty,
        'per_piece': l.perPiece,
        'tag': l.tag,
        if (l.adopt) 'adopt': true,
      };

  static FreeLine _lineOf(Map<String, dynamic> l) => (
        locationId: l['location_id'] as int,
        place: '${l['place']}',
        itemId: l['item_id'] as int,
        sku: '${l['sku']}',
        uom: '${l['uom'] ?? ''}',
        qty: '${l['qty']}',
        perPiece: l['per_piece'] == true,
        tag: l['tag'] as String?,
        adopt: l['adopt'] == true,
      );

  @override
  Map<String, Object?>? draftNow() => _lines.isEmpty
      ? null
      : {
          'place': _place == null ? null : {'id': _place!.id, 'code': _place!.code, 'warehouse_id': _place!.warehouseId},
          'lines': [for (final l in _lines) _lineJson(l)],
          if (_stepId case final id?) ...{'step': id, 'sent': _inStep.length},
          'supplier': _supplier.text,
          'note': _note.text,
          'held': ?_held,
        };

  @override
  void restoreDraft(Map<String, dynamic> d) {
    final p = d['place'];
    _place = p is Map ? (id: p['id'] as int, code: '${p['code']}', warehouseId: p['warehouse_id'] as int? ?? 1) : null;
    _lines
      ..clear()
      ..addAll((d['lines'] as List).cast<Map<String, dynamic>>().map(_lineOf));
    _supplier.text = '${d['supplier'] ?? ''}';
    _note.text = '${d['note'] ?? ''}';
    _held = d['held'] as String?;
    _stepId = null;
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
      scanHere(_get, code, context: context, warehouseId: _place?.warehouseId);

  /// The goods step: an item; a tag only for the goods counted now (not before an item, not for a piece-tracked item).
  Future<void> _scanGoods(String code) async {
    final s = await _scan(code, 'item');
    if (s.kind == 'item') return _typed ? unawaited(_switchItem(s.items.first)) : _setItem(s.items.first);
    if (!s.isTag && !s.adoptable) {
      return fail(isWebLink(code) ? t('scan.web_link') : t('ret.unknown_item', {'code': code}));
    }
    if (_stage != FreeStage.qty) return fail(t('rcf.item_first'));
    if (s.kind == 'bad_tag') return fail(t('err.bad_tag'));
    if (_perPiece) return fail(t('rcf.pieces'));
    if (s.adoptable) return unawaited(_adoptTag(s.code)); // asked after the scan step, not under its busy bar
    setState(() {
      _tag = s.code;
      _adopt = false;
    });
    ok();
  }

  /// AI review v19 #2 A3: a code of the label shape is the tag of the line only after the person says it is a new label.
  Future<void> _adoptTag(String code) async {
    if (!await askAdopt(code) || !mounted || _stage != FreeStage.qty) return;
    setState(() {
      _tag = code;
      _adopt = true;
    });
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

  /// AI review v19 S6: the next item while a count is typed asks first — add the started line, or drop it on purpose.
  /// ESC leaves the started line as it is.
  Future<void> _switchItem(Map<String, dynamic> next) async {
    final qty = _qty.text.trim();
    final add = await askYesNo(
      t('lines.unfinished_q', {'sku': '${_item!['sku']}', 'qty': qty}),
      escapeNo: false,
      yes: t('lines.unfinished_add', {'qty': qty}),
      no: t('lines.unfinished_drop'),
    );
    if (add == null || !mounted) return;
    if (add) {
      await _add();
      if (_item != null || !mounted || _lines.length > maxStepLines) return; // not added (a bad count, a full list): the started line stays
    }
    _setItem(next);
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
      locationId: _place!.id,
      place: _place!.code,
      itemId: item['item_id'] as int,
      sku: '${item['sku']}',
      uom: '${item['uom'] ?? ''}',
      qty: qtyText(q),
      perPiece: _perPiece,
      tag: _tag,
      adopt: _tag != null && _adopt,
    );
    // one step takes at most 100 lines: the person may send these first, this line then starts the next list
    // (review v17 S4, v18 M3)
    if (_lines.length >= maxStepLines) {
      final send = await askYesNo(t('lines.full_q', {'max': '$maxStepLines'}),
          detail: t('lines.full_detail'), yes: t('lines.full_send'), no: t('lines.full_wait'));
      if (send == true && mounted) await _receive(ask: false, over: line);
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

  Future<void> _receive({bool ask = true, FreeLine? over}) async {
    if (ask || _held != null) {
      final yes = await askYesNo(t('rcf.send_q', {'n': t.n('iss.lines', _inStep.length)}),
          careful: _held != null, detail: _held);
      if (yes != true || !mounted) return;
    }
    final supplier = _supplier.text.trim(), note = _note.text.trim();
    await _send(
      WorkStep('receive_free', {
        'warehouse_id': _place!.warehouseId,
        'receipt_lines': [
          for (final l in _inStep)
            {
              'item_id': l.itemId,
              'qty': l.qty,
              'location_id': l.locationId,
              'tag_code': ?l.tag,
              if (l.adopt) 'adopt': true,
            },
        ],
        if (supplier.isNotEmpty) 'supplier': supplier,
        if (note.isNotEmpty) 'delivery_note': note,
      }),
      over: over,
    );
  }

  /// [over]: the line that did not fit into the sent ones — after the answer it is the first line of the next list,
  /// with the same supplier and delivery note at the same place.
  Future<void> _send(WorkStep step, {FreeLine? over}) async {
    Map<String, dynamic>? r;
    final sent = _inStep;
    if (over != null) {
      setState(() {
        _lines.add(over);
        _item = null;
        _tag = null;
        _stage = FreeStage.item;
      });
    }
    _stepId = step.id;
    keepDraft();
    // B2 offline (design 20, 4.1): lines of known goods are foretold — the receipt goes into the queue of the device
    // (its own document). A piece-tracked item gets new tags to print and a new label needs the server: they wait.
    final lines = (step.args['receipt_lines'] as List).cast<Map<String, Object?>>();
    final foretold = lines.every((l) => l['adopt'] != true) && sent.every((l) => !l.perPiece);
    final label = linesLabel(t, [for (final l in sent) (qty: l.qty, uom: l.uom, sku: l.sku, place: l.place)]);
    await guard(() async => r = foretold
        ? await runQueued(step, 'free:${step.id}', label: label)
        : await run(step, label: label, of: 'free:${step.id}'));
    if (!mounted) return;
    if (r == null) {
      if (pending == null) {
        _stepId = null;
        _held = heldBack ?? _held;
        keepDraft(); // refused: the lines are still only on the reader
      }
      return;
    }
    _stepId = null;
    _held = null;
    setState(() {
      _lines.removeRange(0, sent.length);
      _item = null;
      _tag = null;
      _newTags = [for (final c in r!['tags'] as List? ?? const []) '$c'];
      if (_lines.isNotEmpty) {
        _stage = FreeStage.item;
      } else {
        _supplier.clear();
        _note.clear();
        _place = _receiptPlace();
        _stage = _place == null ? FreeStage.place : FreeStage.item;
      }
    });
    final next = _lines.firstOrNull;
    if (next != null) keepDraft();
    final done = r!['queued'] == true ? t('rcf.kept', {'n': t.n('iss.lines', lines.length)}) : t('rcf.done', {'no': r!['erp_doc_no']});
    ok([done, if (next != null) t('lines.next_kept', {'sku': next.sku})].join(' '));
  }

  /// Back / system Back with collected lines: they are only on the reader, so they are dropped on purpose or kept
  /// (systematic flow test: Back dropped them without a word).
  /// The started line counts too (AI review v19 S6): an item with a typed count, not yet added.
  Future<void> _leave() async {
    final open = _lines.length + (_typed ? 1 : 0);
    if (open == 0) return Navigator.pop(context);
    final drop = await askYesNo(
      t('iss.leave_q', {'n': t.n('iss.lines', open)}),
      icon: Icons.delete_outline,
      careful: true,
      detail: t('rcf.leave_detail'),
      yes: t('iss.leave_yes'),
      no: t('iss.leave_no'),
    );
    if (drop != true || !mounted) return;
    setState(() {
      _lines.clear();
      _item = null;
    });
    dropDraft();
    Navigator.pop(context);
  }

  List<FreeLine> get _inStep => _lines.take(maxStepLines).toList();
  bool get _typed => _item != null && _qty.text.trim().isNotEmpty;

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
      canPop: _lines.isEmpty && _item == null,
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
                          if (_lines.isEmpty) _held = null;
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
                  label: Text('${t('rcf.send').toUpperCase()} · ${t.n('iss.lines', _inStep.length)}',
                      overflow: TextOverflow.ellipsis),
                )
              : null),
      ),
    );
  }
}
