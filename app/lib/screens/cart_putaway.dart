import 'package:flutter/material.dart';

import '../app_scope.dart';
import '../scan.dart';
import '../sound.dart';
import '../steps.dart';
import '../theme/stow_theme.dart';
import '../widgets/scan_bar.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';
import 'putaway.dart' show PutRow;

/// One stop of the route of a cart (GET /v1/work/putaway-route): an item (or a whole tag) and where it goes.
class CartStop {
  CartStop.fromJson(Map<String, dynamic> j)
    : itemId = j['item_id'] as int,
      sku = '${j['sku']}',
      itemName = '${j['item_name'] ?? ''}',
      uom = '${j['uom'] ?? ''}',
      qty = formatQty('${j['qty']}'),
      tag = j['tag_code'] as String?,
      placeId = j['location_id'] as int?,
      place = j['location_code'] as String?,
      others = [
        for (final o in (j['others'] as List? ?? const []))
          '${(o as Map<String, dynamic>)['location_code']} (${formatQty('${o['qty']}')} ${j['uom'] ?? ''})',
      ];

  final int itemId;
  final String sku;
  final String itemName;
  final String uom;
  final String qty;
  final String? tag; // a whole tag on the cart: it goes onto the place as it is
  final int? placeId; // suggested place: where the item lies already; null = the worker chooses
  final String? place;
  final List<String> others; // other places where the item lies
}

enum CartStage { load, loadQty, stop, stopQty }

/// Directed putaway with a cart (Z91): goods from the ramp onto the cart, then the route stop by stop — the
/// suggested place is where the item already lies; "Other place" says why (full = not suggested again).
class CartPutawayScreen extends StatefulWidget {
  const CartPutawayScreen({super.key, required this.cartId, required this.cartCode});

  final int cartId;
  final String cartCode;

  @override
  State<CartPutawayScreen> createState() => _CartPutawayScreenState();
}

class _CartPutawayScreenState extends State<CartPutawayScreen> with ScanListener, WorkSteps {
  List<PutRow>? _ramp;
  List<CartStop>? _stops;
  CartStage _stage = CartStage.load;
  PutRow? _loadRow;
  int _at = 0; // the current stop
  int? _targetId;
  String? _targetCode;
  String? _reason; // why not the suggested place: full / other
  bool _manual = false;
  final _qty = TextEditingController();

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_stops == null && !busy) guard(_load);
  }

  @override
  void dispose() {
    _qty.dispose();
    super.dispose();
  }

  Future<Map<String, dynamic>> _get(String path, Map<String, Object?> query) =>
      withSession(context, (s) => s.api!.get(path, token: s.token, query: query));

  Future<void> _load() async {
    final ramp = await _get('/v1/work/putaway', {});
    final route = await _get('/v1/work/putaway-route', {'cart_location_id': widget.cartId});
    if (!mounted) return;
    final current = _stop;
    setState(() {
      _ramp = [for (final x in ramp['rows'] as List) PutRow.fromJson(x as Map<String, dynamic>)];
      _stops = [for (final x in route['stops'] as List) CartStop.fromJson(x as Map<String, dynamic>)];
      // the stops are re-sorted by the route (a new suggestion after "full"): stay on the same item; a finished stop
      // is gone and its index is the next one
      final same = current == null ? -1 : _stops!.indexWhere((s) => s.itemId == current.itemId && s.tag == current.tag);
      if (same >= 0) _at = same;
      if (_at >= _stops!.length) _at = 0;
    });
  }

  CartStop? get _stop => _stops == null || _stops!.isEmpty ? null : _stops![_at];

  bool get _onRoute => _stage == CartStage.stop || _stage == CartStage.stopQty;

  void _clearTarget() {
    _targetId = null;
    _targetCode = null;
    _reason = null;
    _manual = false;
  }

  @override
  void onScan(Scan scan) {
    if (blocked) return;
    final code = scan.code.trim();
    if (_onRoute) {
      // the question "why not the suggested place" comes after the lookup, without the busy indicator under it
      guard(() => _scanAtStop(code, code.toUpperCase(), scan.manual)).then((_) => _askWhy());
    } else {
      guard(() => _scanLoad(code, code.toUpperCase(), scan.manual));
    }
  }

  @override
  void onKey(PadKey key) {
    if (blocked) return;
    if (_stage == CartStage.loadQty) qtyKey(key, _qty, _confirmLoad);
    if (_stage == CartStage.stopQty) qtyKey(key, _qty, _confirmStop);
  }

  Future<Set<int>> _itemIds(String code) async {
    final r = await _get('/v1/items', {'code': code});
    return {for (final x in r['rows'] as List) (x as Map<String, dynamic>)['item_id'] as int};
  }

  Future<Map<String, dynamic>?> _location(String code) async {
    final r = await _get('/v1/locations', {'code': code});
    final rows = r['rows'] as List;
    return rows.isEmpty ? null : rows.first as Map<String, dynamic>;
  }

  // ---- loading from the ramp ----

  Future<void> _scanLoad(String code, String upper, bool manual) async {
    final ramp = _ramp ?? const <PutRow>[];
    final tagged = ramp.where((r) => r.isTag && r.locationCode == upper).firstOrNull;
    if (tagged != null) return _loadTag(upper);
    final ids = await _itemIds(code);
    final row = ramp.where((r) => !r.isTag && ids.contains(r.itemId)).firstOrNull;
    if (row == null) {
      final known = ids.isNotEmpty || (await _location(upper))?['kind'] == 'tag';
      return fail(t(known ? 'pcart.not_on_ramp' : 'put.unknown_code', {'code': code}));
    }
    _selectLoad(row, manual: manual);
    ok();
  }

  void _selectLoad(PutRow row, {bool manual = false}) {
    _loadRow = row;
    _manual = manual;
    suggestQty(_qty, row.qty);
    _stage = CartStage.loadQty;
  }

  Future<void> _loadTag(String tag) async {
    final r = await run(WorkStep('load_cart', {'cart_location_id': widget.cartId, 'tag_code': tag}));
    if (r == null || !mounted) return;
    await _load();
    ok(t('pcart.tag_loaded', {'tag': tag}));
  }

  Future<void> _confirmLoad() async {
    final row = _loadRow!;
    final q = parseQty(_qty.text);
    if (q == null) return fail(t('pick.bad_qty'));
    await guard(() async {
      final r = await run(
        WorkStep('load_cart', {
          'cart_location_id': widget.cartId,
          'stock_id': row.stockId,
          'qty': qtyText(q),
          'entry_method': _manual ? 'manual' : 'scan',
        }),
      );
      if (r == null || !mounted) return;
      _loadRow = null;
      _manual = false;
      _stage = CartStage.load;
      await _load();
      ok(t('pcart.loaded', {'qty': qtyText(q), 'uom': row.uom, 'sku': row.sku}));
    });
  }

  /// Receipts whose goods lie on the ramp (number, id), in the order of the ramp.
  List<(int, String)> get _receipts {
    final out = <int, String>{};
    for (final r in _ramp ?? const <PutRow>[]) {
      if (r.orderId != null) out.putIfAbsent(r.orderId!, () => r.docNo ?? '${r.orderId}');
    }
    return [for (final e in out.entries) (e.key, e.value)];
  }

  Future<void> _wholeReceipt() async {
    final all = _receipts;
    var pick = all.length == 1 ? all.single : null;
    pick ??= await showDialog<(int, String)>(
      context: context,
      builder: (ctx) => SimpleDialog(
        title: Text(t('pcart.choose_receipt')),
        children: [
          for (final r in all)
            SimpleDialogOption(
              key: Key('pcart.receipt.${r.$1}'),
              onPressed: () => Navigator.pop(ctx, r),
              child: Text(r.$2, style: const TextStyle(fontSize: 20)),
            ),
        ],
      ),
    );
    final chosen = pick;
    if (chosen == null || !mounted) return;
    await guard(() async {
      final r = await run(WorkStep('load_receipt_to_cart', {'cart_location_id': widget.cartId, 'order_id': chosen.$1}));
      if (r == null || !mounted) return;
      await _load();
      ok(t('pcart.receipt_loaded', {'doc': chosen.$2}));
    });
  }

  void _go() => setState(() {
    error = null;
    info = null;
    _at = 0;
    _clearTarget();
    _stage = CartStage.stop;
  });

  // ---- the route ----

  Future<void> _scanAtStop(String code, String upper, bool manual) async {
    final stop = _stop;
    if (stop == null) return;
    final loc = await _location(upper);
    if (loc == null || loc['kind'] == 'tag' && loc['tag_item_id'] != stop.itemId) {
      final ids = await _itemIds(code);
      final i = _stops!.indexWhere((s) => ids.contains(s.itemId));
      if (i >= 0) {
        // an item from the cart: its stop now
        setState(() {
          _at = i;
          _clearTarget();
          _stage = CartStage.stop;
        });
        return ok();
      }
      if (ids.isNotEmpty) return fail(t('pcart.not_on_cart', {'code': code}));
      return fail(t(loc == null ? 'pick.unknown_place' : 'put.tag_other_item', {'code': code}));
    }
    if (loc['kind'] == 'cart') return fail(t('pcart.scan_place_not_cart'));
    final id = loc['location_id'] as int;
    final placeId = loc['kind'] == 'tag' ? loc['parent_id'] as int? : id;
    if (stop.placeId != null && placeId != stop.placeId && _reason == null) {
      _why = (id, upper, manual);
      return;
    }
    await _toPlace(stop, id, upper, manual, _reason);
  }

  (int, String, bool)? _why; // a scanned place that is not the suggestion: asked why after the lookup

  Future<void> _askWhy() async {
    final w = _why;
    _why = null;
    final stop = _stop;
    if (w == null || stop == null || !mounted) return;
    final full = await askYesNo(
      t('pcart.why_other', {'place': stop.place}),
      yes: t('pcart.full'),
      no: t('pcart.other_reason'),
      escapeNo: false,
      icon: Icons.shelves,
    );
    if (full == null || !mounted) return;
    await guard(() async {
      if (full && !await _markFull(stop)) return;
      await _toPlace(stop, w.$1, w.$2, w.$3, full ? 'full' : 'other');
    });
  }

  Future<void> _toPlace(CartStop stop, int id, String code, bool manual, String? reason) async {
    _targetId = id;
    _targetCode = code;
    _reason = reason;
    _manual = _manual || manual;
    if (stop.tag != null) return _moveTag(stop);
    suggestQty(_qty, stop.qty);
    setState(() => _stage = CartStage.stopQty);
    ok();
  }

  Future<bool> _markFull(CartStop stop) async {
    final r = await run(WorkStep('mark_full', {'location_id': stop.placeId, 'item_id': stop.itemId}));
    return r != null;
  }

  Future<void> _moveTag(CartStop stop) async {
    final r = await run(WorkStep('tag_move', {'tag_code': stop.tag, 'to_location_id': _targetId}));
    if (r == null || !mounted) return;
    await _afterStop(t('put.tag_done', {'tag': stop.tag, 'place': _targetCode}));
  }

  Future<void> _confirmStop() async {
    final stop = _stop!;
    final q = parseQty(_qty.text);
    if (q == null) return fail(t('pick.bad_qty'));
    await guard(() async {
      final r = await run(
        WorkStep('unload_cart', {
          'cart_location_id': widget.cartId,
          'item_id': stop.itemId,
          'qty': qtyText(q),
          'location_id': _targetId,
          'reason': ?_reason,
          'entry_method': _manual ? 'manual' : 'scan',
        }),
      );
      if (r == null || !mounted) return;
      await _afterStop(t('pcart.unloaded', {'qty': qtyText(q), 'uom': stop.uom, 'place': _targetCode}));
    });
  }

  Future<void> _afterStop(String text) async {
    _clearTarget();
    _stage = CartStage.stop;
    await _load();
    if (!mounted) return;
    if (_stops!.isEmpty) {
      setState(() => _stage = CartStage.load);
      ok(t('pcart.done'), Cue.done);
    } else {
      ok(text);
    }
  }

  /// "Other place": full = the place takes no more of the item, the next suggestion comes; other = scan any place.
  Future<void> _otherPlace() async {
    final stop = _stop!;
    final full = await askYesNo(
      t('pcart.why_other', {'place': stop.place}),
      yes: t('pcart.full'),
      no: t('pcart.other_reason'),
      escapeNo: false,
      icon: Icons.shelves,
    );
    if (full == null || !mounted) return;
    if (!full) {
      setState(() => _reason = 'other');
      return warn(t('pcart.scan_other'));
    }
    await guard(() async {
      if (!await _markFull(stop)) return;
      await _load();
      if (mounted) warn(t('pcart.marked_full', {'place': stop.place}));
    });
  }

  void _skip() => setState(() {
    error = null;
    info = null;
    _clearTarget();
    _stage = CartStage.stop;
    _at = (_at + 1) % _stops!.length;
  });

  void _cancel() => setState(() {
    error = null;
    _loadRow = null;
    _clearTarget();
    _stage = _onRoute ? CartStage.stop : CartStage.load;
  });

  @override
  Future<void> retry() async {
    final step = pending;
    if (step == null) return guard(_load);
    Map<String, dynamic>? r;
    await guard(() async => r = await run(step));
    if (r == null || !mounted) return;
    if (step.command == 'unload_cart' || step.command == 'tag_move') {
      await guard(() => _afterStop(t('pcart.step_done')));
    } else if (step.command != 'mark_full') {
      // loading: back to the ramp; "full" waits for the place scan again
      _loadRow = null;
      _stage = _onRoute ? CartStage.stop : CartStage.load;
      await guard(_load);
      if (mounted && error == null) ok(t('pcart.step_done'));
    }
  }

  @override
  bool get canReload => _stops == null;

  String _prompt() {
    final stop = _stop;
    return switch (_stage) {
      CartStage.load => t('pcart.scan_load'),
      CartStage.loadQty => t('pcart.check_qty'),
      CartStage.stop when stop?.place == null || _reason != null => t('pcart.scan_any_place'),
      CartStage.stop => t('pcart.scan_place', {'place': stop!.place}),
      CartStage.stopQty => t('put.check_qty'),
    };
  }

  ScanBar _scanBar() => switch (_stage) {
    CartStage.load => ScanBar(
      prompt: _prompt(),
      kind: ScanKind.article,
      title: t('pcart.l.load'),
      hint: t('pcart.hint_load'),
    ),
    CartStage.loadQty || CartStage.stopQty => ScanBar(
      prompt: _prompt(),
      kind: ScanKind.count,
      label: t('scan.l.check'),
      title: t('pick.and_confirm'),
      hint: t('recv.hint_qty'),
    ),
    CartStage.stop => ScanBar(
      prompt: _prompt(),
      kind: ScanKind.location,
      title: t('pcart.l.place'),
      hint: t('pcart.hint_place'),
    ),
  };

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final stops = _stops ?? const <CartStop>[];
    final qtyStage = _stage == CartStage.loadQty || _stage == CartStage.stopQty;
    return WorkScaffold(
      title: t('pcart.title', {'cart': widget.cartCode}),
      busy: busy,
      error: error,
      actions: [
        if (_stage == CartStage.stop)
          IconButton(
            key: const Key('pcart.load_more'),
            tooltip: t('pcart.load_more'),
            icon: const Icon(Icons.add_shopping_cart),
            onPressed: blocked ? null : () => setState(() => _stage = CartStage.load),
          ),
        IconButton(
          tooltip: t('common.refresh'),
          icon: const Icon(Icons.refresh),
          onPressed: busy ? null : () => guard(_load),
        ),
      ],
      messages: messages(theme),
      scanBar: _scanBar(),
      body: ListView(
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: [
          if (_stage == CartStage.loadQty) _loadCard(_loadRow!),
          if (_onRoute && _stop != null) _stopCard(_stop!, stops.length),
          if (_stage == CartStage.load) ..._loadList(stops),
        ],
      ),
      secondary: [
        if (qtyStage || (_onRoute && _targetId != null))
          OutlinedButton.icon(
            key: const Key('pcart.cancel'),
            onPressed: blocked ? null : _cancel,
            icon: const Icon(Icons.close),
            label: Text(t('put.cancel')),
          ),
        if (_stage == CartStage.stop && _stop?.place != null && _reason == null)
          OutlinedButton(
            key: const Key('pcart.other_place'),
            onPressed: blocked ? null : _otherPlace,
            child: Text(t('pcart.other_place')),
          ),
        if (_stage == CartStage.stop && stops.length > 1)
          OutlinedButton(key: const Key('pcart.skip'), onPressed: blocked ? null : _skip, child: Text(t('pcart.skip'))),
        if (_stage == CartStage.load && _receipts.isNotEmpty)
          OutlinedButton(
            key: const Key('pcart.whole_receipt'),
            onPressed: blocked ? null : _wholeReceipt,
            child: Text(
              _receipts.length == 1
                  ? t('pcart.whole_receipt', {'doc': _receipts.single.$2})
                  : t('pcart.whole_receipt_any'),
              textAlign: TextAlign.center,
            ),
          ),
      ],
      primary: switch (_stage) {
        CartStage.load when stops.isNotEmpty => FilledButton.icon(
          key: const Key('pcart.go'),
          onPressed: blocked ? null : _go,
          icon: const Icon(Icons.route),
          label: Text(t('pcart.go')),
        ),
        CartStage.loadQty || CartStage.stopQty => FilledButton.icon(
          key: const Key('pcart.confirm'),
          onPressed: blocked ? null : (_stage == CartStage.loadQty ? _confirmLoad : _confirmStop),
          icon: const Icon(Icons.check),
          label: ListenableBuilder(
            listenable: _qty,
            builder: (_, _) => Text(
              t('pick.confirm_qty', {
                'qty': _qty.text,
                'uom': _stage == CartStage.loadQty ? _loadRow!.uom : _stop!.uom,
              }),
              overflow: TextOverflow.ellipsis,
            ),
          ),
        ),
        _ => null,
      },
    );
  }

  List<Widget> _loadList(List<CartStop> stops) {
    final ramp = _ramp ?? const <PutRow>[];
    final muted = Theme.of(context).colorScheme.onSurfaceVariant;
    return [
      ListHeader('${t('pcart.on_cart')} · ${widget.cartCode}'),
      if (_stops != null && stops.isEmpty) EmptyState(icon: Icons.shopping_cart, title: t('pcart.empty')),
      for (final s in stops)
        ListCard(
          key: Key('pcart.item.${s.tag ?? s.itemId}'),
          trailing: QtyHero(s.qty, s.uom, size: 30),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(s.sku, style: monoStyle(context, 20, context.stowColors.articleText)),
              Text(s.itemName, maxLines: 1, overflow: TextOverflow.ellipsis, style: const TextStyle(fontSize: 16)),
              if (s.tag != null) Text(s.tag!, style: TextStyle(fontSize: 14, color: muted)),
            ],
          ),
        ),
      if (ramp.isNotEmpty) ListHeader('${t('put.on_ramp')} · ${ramp.first.placeCode}'),
      for (final r in ramp)
        ListCard(
          key: Key('pcart.ramp.${r.stockId}'),
          onTap: blocked
              ? null
              : () => r.isTag ? guard(() => _loadTag(r.locationCode)) : setState(() => _selectLoad(r, manual: true)),
          trailing: QtyHero(r.qty, r.uom, size: 30),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(r.sku, style: monoStyle(context, 20, context.stowColors.articleText)),
              Text(r.itemName, maxLines: 1, overflow: TextOverflow.ellipsis, style: const TextStyle(fontSize: 16)),
              if (r.isTag) Text(r.locationCode, style: TextStyle(fontSize: 14, color: muted)),
            ],
          ),
        ),
    ];
  }

  Widget _loadCard(PutRow row) => TaskCard(
    children: [
      Text(row.sku, key: const Key('pcart.sku'), style: monoStyle(context, 26, context.stowColors.articleText)),
      Text(row.itemName, style: const TextStyle(fontSize: 18)),
      const SizedBox(height: 8),
      checkLine(true, t('pcart.to_cart', {'cart': widget.cartCode})),
      const Divider(height: 28),
      FieldLabel(t('pick.l.qty'), align: TextAlign.center),
      const SizedBox(height: 8),
      QtyField(controller: _qty, uom: row.uom, fieldKey: const Key('pcart.qty')),
    ],
  );

  Widget _stopCard(CartStop s, int total) {
    final c = context.stowColors;
    final place = _reason == null ? s.place : null;
    return TaskCard(
      children: [
        Text(
          t('pcart.stop', {'n': _at + 1, 'total': total}),
          style: TextStyle(fontSize: 16, color: Theme.of(context).colorScheme.onSurfaceVariant),
        ),
        const SizedBox(height: 6),
        Text(
          place == null ? t('pcart.no_place') : t('pcart.go_to', {'place': place}),
          key: const Key('pcart.place'),
          style: monoStyle(context, place == null ? 20 : 30, c.locationText),
        ),
        const SizedBox(height: 10),
        Text(s.sku, key: const Key('pcart.stop_sku'), style: monoStyle(context, 24, c.articleText)),
        Text(s.itemName, style: const TextStyle(fontSize: 18)),
        Text(
          s.tag == null ? t('pcart.put', {'qty': s.qty, 'uom': s.uom}) : t('pcart.whole_tag', {'tag': s.tag}),
          style: const TextStyle(fontSize: 20, fontWeight: FontWeight.w800),
        ),
        if (s.others.isNotEmpty)
          Padding(
            padding: const EdgeInsets.only(top: 6),
            child: Text(t('pcart.others', {'places': s.others.join(', ')}), style: const TextStyle(fontSize: 16)),
          ),
        if (_targetCode != null) checkLine(true, t('put.to', {'place': _targetCode})),
        if (_stage == CartStage.stopQty) ...[
          const Divider(height: 28),
          FieldLabel(t('pick.l.qty'), align: TextAlign.center),
          const SizedBox(height: 8),
          QtyField(controller: _qty, uom: s.uom, fieldKey: const Key('pcart.qty')),
        ],
      ],
    );
  }
}
