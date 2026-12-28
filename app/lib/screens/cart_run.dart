import 'package:flutter/material.dart';

import '../api.dart';
import '../app_scope.dart';
import '../scan.dart';
import '../steps.dart';
import '../theme/stow_theme.dart';
import '../widgets/scan_bar.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';

/// A run that collects onto a cart (batch, or a part that is merged later): scan the cart, collect every stop
/// (place × item, the sum for all orders of the run), then take the cart to the merge place, or sort it into the
/// parcels of the orders at the sort place. The reservation goes with the goods; the order is picked in the parcel.
class CartRunScreen extends StatefulWidget {
  const CartRunScreen({super.key, required this.runId});

  final int runId;

  /// The run collects onto a cart instead of straight into parcels.
  static bool isCartRun(Map<String, dynamic> run) => run['method'] == 'batch' || run['merge_location_id'] != null;

  @override
  State<CartRunScreen> createState() => _CartRunScreenState();
}

enum CartStage { cart, collect, drop, sort, done }

class _CartRunScreenState extends State<CartRunScreen> with ScanListener, WorkSteps {
  Map<String, dynamic>? _run;
  int? _placeId; // collect: the stop place scanned
  String? _placeCode;
  Map<String, dynamic>? _group; // collect: the stop (place × item) to take
  int? _sortItem; // sort: the item scanned from the cart
  List<Map<String, dynamic>> _targets = const [];

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    watchRefusals(_doc, _load);
    if (_run == null && !busy) _load();
  }

  Future<Map<String, dynamic>> _get(String path, [Map<String, Object?> query = const {}]) =>
      withSession(context, (s) => s.api!.get(path, token: s.token, query: query));

  /// B2 offline: the steps of this run in the queue of the device.
  String get _doc => 'run:${widget.runId}';

  Future<void> _load() async {
    startBusy();
    try {
      final r = await loadDoc(_doc, () => _get('/v1/runs/${widget.runId}'), again: _load);
      if (!mounted) return;
      learnCodes(_get, r['codes']); // B2: the codes of the run read without a call
      setState(() {
        _run = _withQueued(r);
        final g = _group;
        if (g == null) {
          // only the place was scanned: nothing is left to collect there, the next stop is scanned
          if (!_collect.any((x) => x['location_id'] == _placeId)) _placeId = _placeCode = null;
          return;
        }
        // the stop chosen as the run has it now; collected meanwhile (sent again from "Not through") it is not offered
        _group = _collect.where((x) => x['location_id'] == g['location_id'] && x['item_id'] == g['item_id']).firstOrNull;
        if (_group == null) _placeId = _placeCode = null;
      });
      await _sortAgain();
    } catch (e) {
      fail(e);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  /// The item chosen for sorting as the run has it now: sorted meanwhile (sent again from "Not through") it is not
  /// offered again (review v22 A25).
  Future<void> _sortAgain() async {
    final item = _sortItem;
    if (item == null) return;
    var targets = const <Map<String, dynamic>>[];
    if (_onCart.any((x) => x['item_id'] == item)) {
      final r = await _get('/v1/runs/${widget.runId}/sort', {'item_id': item});
      targets = [for (final x in r['targets'] as List) x as Map<String, dynamic>];
    }
    if (!mounted || _sortItem != item) return;
    setState(() {
      _targets = targets;
      if (targets.isEmpty) _sortItem = null;
    });
  }

  List<Map<String, dynamic>> get _collect =>
      [for (final g in (_run?['collect'] as List?) ?? const []) g as Map<String, dynamic>];

  List<Map<String, dynamic>> get _onCart =>
      [for (final g in (_run?['cart'] as List?) ?? const []) g as Map<String, dynamic>];

  CartStage get _stage {
    final run = _run;
    if (run == null) return CartStage.cart;
    if (run['status'] == 'done' || run['status'] == 'cancelled' || run['cart_dropped_at'] != null) {
      return CartStage.done;
    }
    if (run['cart_code'] == null) return CartStage.cart;
    if (_collect.isNotEmpty) return CartStage.collect;
    return run['merge_location_id'] != null ? CartStage.drop : CartStage.sort;
  }

  @override
  void onScan(Scan scan) {
    if (blocked) return;
    if (_run == null) {
      // the run did not load: a scan cannot be told (it was taken as the cart — the stop became the cart code,
      // systematic flow test 19.12.2026); "Retry" loads the run
      fail(t('err.network'));
      return;
    }
    final code = scan.code.trim();
    final upper = code.toUpperCase();
    switch (_stage) {
      case CartStage.cart:
        _send(WorkStep('start_run', {'run_id': widget.runId, 'cart_code': upper}));
      case CartStage.collect:
        guard(() => _group == null && _placeId == null ? _scanStop(upper) : _scanStopItem(code));
      case CartStage.drop:
        guard(() => _scanDrop(upper));
      case CartStage.sort:
        guard(() => _sortItem == null ? _scanSortItem(code) : _scanParcel(code));
      case CartStage.done:
        break;
    }
  }

  /// The server says what the code is (review v19 H1): a place (or a tag) of a stop, the items of a code.
  Future<Map<String, dynamic>?> _location(String code) async {
    final s = await scanHere(_get, code, context: 'place');
    return s.isPlace ? s.location : null;
  }

  Future<Set<int>> _itemIds(String code) async => (await scanHere(_get, code, context: 'item')).itemIds;

  Future<void> _scanStop(String code) async {
    final loc = await _location(code);
    if (loc == null) return fail(t('pick.unknown_place', {'code': code}));
    final id = loc['location_id'] as int;
    if (!_collect.any((g) => g['location_id'] == id)) {
      // V10: the shelf of goods on a tag — the stop is the tag on it, its scan is required
      final onTag = _collect.where((g) => g['place_id'] == id && g['location_kind'] == 'tag').firstOrNull;
      if (onTag != null) return fail(t('cart.scan_tag', {'place': code, 'tag': onTag['location_code']}));
      return fail(t('cart.not_stop', {'code': code}));
    }
    setState(() {
      _placeId = id;
      _placeCode = code;
    });
    ok();
  }

  Future<void> _scanStopItem(String code) async {
    final ids = await _itemIds(code);
    final g = _collect.where((g) => g['location_id'] == _placeId && ids.contains(g['item_id'])).firstOrNull;
    if (g == null) return fail(t('cart.item_not_here', {'code': code, 'place': _placeCode}));
    setState(() => _group = g);
    ok();
  }

  Future<void> _collectNow() async {
    final g = _group!;
    // V10: goods on a tag are collected by the scanned tag (the server checks the tag, its place and the item)
    final tag = g['location_kind'] == 'tag';
    await _send(
      WorkStep('collect_stop', {
        'run_id': widget.runId,
        'item_id': g['item_id'],
        'qty': formatQty('${g['qty']}'),
        if (tag) 'tag_code': _placeCode else 'location_id': g['location_id'],
      }),
    );
  }

  Future<void> _scanDrop(String code) async {
    final loc = await _location(code);
    if (loc == null) return fail(t('pick.unknown_place', {'code': code}));
    await _send(WorkStep('drop_cart', {'run_id': widget.runId, 'location_id': loc['location_id']}));
  }

  Future<void> _scanSortItem(String code) async {
    for (final id in await _itemIds(code)) {
      final r = await _get('/v1/runs/${widget.runId}/sort', {'item_id': id});
      final targets = [for (final x in r['targets'] as List) x as Map<String, dynamic>];
      if (targets.isNotEmpty) {
        setState(() {
          _sortItem = id;
          _targets = targets;
        });
        return ok();
      }
    }
    fail(t('cart.not_on_cart', {'code': code}));
  }

  /// The parcel of one of the orders: an open parcel of the order (or of its shipment), or a new SSCC for an order
  /// that has no parcel yet (only when one order is left without one).
  Future<void> _scanParcel(String label) async {
    final code = ssccOf(label);
    if (code == null) return fail(t('pick.not_sscc', {'code': label}));
    int parcelId;
    try {
      parcelId = (await _get('/v1/parcels/$code'))['parcel_id'] as int;
    } on ApiException catch (e) {
      if (e.status != 404) rethrow;
      final bare = _targets.where((x) => ((x['parcels'] as List?) ?? const []).isEmpty).toList();
      if (bare.length != 1) return fail(t('cart.which_order'));
      final r = await run(WorkStep('open_parcel', {'order_id': bare.single['order_id'], 'sscc': code}));
      if (r == null) return;
      parcelId = r['parcel_id'] as int;
    }
    final target = _targets.where((x) => ((x['parcels'] as List?) ?? const []).contains(parcelId)).firstOrNull;
    await _send(WorkStep('sort_item', {
      'run_id': widget.runId, 'item_id': _sortItem, 'parcel_id': parcelId,
      'qty': formatQty('${(target ?? _targets.first)['qty']}'),
    }));
  }

  /// Design 20, 4.1: collecting a stop is foretold (the whole stop goes onto the cart); the cart, the drop and the
  /// sorting need the server and go after the steps of the run in the queue.
  Future<void> _send(WorkStep step) async {
    Map<String, dynamic>? r;
    final g = _group;
    await guard(() async => r = step.command == 'collect_stop'
        ? await runQueued(step, _doc, label: '${formatQty('${step.args['qty']}')} ${g?['uom'] ?? ''} · ${g?['sku'] ?? ''} · '
            '${_placeCode ?? g?['place_code'] ?? ''} → ${_run?['cart_code'] ?? ''}')
        : await runAfterQueue(step, _doc, label: step.command == 'sort_item' ? _sortLabel(step) : null));
    if (r == null || !mounted) return;
    if (r!['queued'] == true) {
      setState(() {
        _run = _withQueued(_run!);
        _placeId = null;
        _placeCode = null;
        _group = null;
      });
      return ok(t('cart.collected', {'qty': formatQty('${step.args['qty']}'), 'uom': g?['uom'] ?? ''}));
    }
    await _after(step, r!);
  }

  String _sortLabel(WorkStep step) {
    final x = _onCart.where((x) => x['item_id'] == step.args['item_id']).firstOrNull;
    return '${formatQty('${step.args['qty']}')} ${x?['uom'] ?? ''} · ${x?['sku'] ?? ''} · ${_run?['cart_code'] ?? ''}';
  }

  /// The run with the stops collected in the queue (not refused) moved from the list to collect onto the cart: the
  /// server has not got them yet, a reload must not offer them a second time (review run 254).
  Map<String, dynamic> _withQueued(Map<String, dynamic> run, [WorkStep? written]) {
    final waiting = [
      for (final q in waitingOf(_doc)) if (q.step.command == 'collect_stop') q.step.args,
      if (written?.command == 'collect_stop') written!.args,
    ];
    if (waiting.isEmpty) return run;
    bool done(Map g) => waiting.any((a) =>
        a['item_id'] == g['item_id'] &&
        (a['tag_code'] != null ? a['tag_code'] == g['location_code'] : a['location_id'] == g['location_id']));
    final collect = [for (final g in (run['collect'] as List? ?? const [])) g as Map<String, dynamic>];
    return {
      ...run,
      'collect': [for (final g in collect) if (!done(g)) g],
      'cart': [
        ...(run['cart'] as List? ?? const []),
        for (final g in collect)
          if (done(g)) {...g, 'task_id': 'queued.${g['location_id']}.${g['item_id']}', 'slot_no': null},
      ],
    };
  }

  @override
  Future<void> retry() async {
    final step = pending;
    if (step != null) return _send(step);
    if (_run == null || refusalUnread) {
      await _load();
      if (_run != null && !refusalUnread && mounted) setState(() => error = null);
    }
  }

  @override
  bool get canReload => (_run == null || refusalUnread) && !busy;

  @override
  Future<void> onRejected(ApiException e) async {
    if (e.code == 'wrong_parcel') {
      final targets = ((e.data as Map?)?['targets'] as List?) ?? const [];
      setState(() => _targets = [for (final x in targets) x as Map<String, dynamic>]);
    } else if (const {'expired', 'over_pick', 'nothing_here'}.contains(e.code)) { // an order of the run was cancelled meanwhile
      _placeId = null; // the stop got another lot (maybe another place): collect from the new list
      _placeCode = null;
      _group = null;
      await readAfterRefusal(_load);
    }
  }

  Future<void> _after(WorkStep step, Map<String, dynamic> r) async {
    final text = switch (step.command) {
      'start_run' => t('run.cart', {'cart': step.args['cart_code']}),
      'collect_stop' => t('cart.collected', {'qty': formatQty('${r['qty']}'), 'uom': _group?['uom'] ?? ''}),
      'drop_cart' => t('cart.dropped'),
      'sort_item' => t('cart.sorted', {'slot': r['slot_no'] ?? '–'}),
      _ => null,
    };
    _placeId = null;
    _placeCode = null;
    _group = null;
    _sortItem = null;
    _targets = const [];
    // written, whatever becomes of the reading after it: a lost one offered the stop again and said only "no network"
    if (step.command == 'collect_stop' && _run != null) _run = _withQueued(_run!, step);
    refusalUnread = true;
    await _load();
    if (!mounted) return;
    if (error != null) {
      if (refusalUnread && step.command != 'collect_stop') _run = null; // what it shows is from before the step
      if (refusalUnread && text != null) fail('$text. ${t('err.network')}');
      return;
    }
    ok(text);
    if (_stage == CartStage.done) Navigator.pop(context, step.command == 'drop_cart' ? t('cart.dropped') : t('cart.done'));
  }

  ScanBar? _scanBar() {
    final run = _run;
    if (run == null) return null;
    return switch (_stage) {
      CartStage.cart => ScanBar(prompt: t('cart.scan_cart'), kind: ScanKind.package, title: t('cart.scan_cart')),
      CartStage.collect when _placeId == null => ScanBar(
          prompt: t('cart.scan_stop'), kind: ScanKind.location, target: '${_collect.first['place_code']}'),
      CartStage.collect when _group == null => ScanBar(
          prompt: t('cart.scan_item'), kind: ScanKind.article, title: t('cart.item_at', {'place': _placeCode})),
      CartStage.collect => ScanBar(prompt: t('cart.take'), kind: ScanKind.count, label: t('scan.l.check'),
          title: t('cart.take')),
      CartStage.drop => ScanBar(prompt: t('cart.scan_drop'), kind: ScanKind.location, target: '${run['merge_code']}',
          hint: t('cart.drop_hint')),
      CartStage.sort when _sortItem == null => ScanBar(
          prompt: t('cart.scan_sort_item'), kind: ScanKind.article, title: t('cart.scan_sort_item')),
      CartStage.sort => ScanBar(prompt: t('cart.scan_parcel'), kind: ScanKind.package, title: t('cart.scan_parcel')),
      CartStage.done => null,
    };
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final run = _run;
    final g = _group;
    return WorkScaffold(
      title: t('run.title'),
      docNo: t('run.no', {'no': widget.runId}),
      busy: busy,
      error: error,
      messages: messages(theme),
      scanBar: _scanBar(),
      body: ListView(
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: [
          if (run != null && _stage == CartStage.collect) ...[
            ListHeader(t.n('run.stops', _collect.length)),
            for (final s in _collect) _line('cart.stop.${s['location_id']}.${s['item_id']}', '${s['place_code']}',
                '${s['sku']}', '${s['item_name'] ?? ''}', '${s['qty']}', '${s['uom'] ?? ''}',
                selected: s == g || (s['location_id'] == _placeId && g == null)),
          ],
          if (run != null && _stage == CartStage.sort)
            for (final x in _targets)
              _line('cart.target.${x['order_id']}', t('run.to_slot', {'n': x['slot_no'] ?? '–'}), '', '',
                  '${x['qty']}', ''),
          if (run != null && (_stage == CartStage.drop || _stage == CartStage.sort) && _targets.isEmpty) ...[
            ListHeader(t('cart.on_cart')),
            for (final s in _onCart)
              _line('cart.item.${s['task_id']}', t('run.to_slot', {'n': s['slot_no'] ?? '–'}), '${s['sku']}',
                  '${s['item_name'] ?? ''}', '${s['qty']}', '${s['uom'] ?? ''}'),
          ],
        ],
      ),
      primary: g != null && _stage == CartStage.collect
          ? FilledButton.icon(
              key: const Key('cart.collect'),
              onPressed: blocked ? null : _collectNow,
              icon: const Icon(Icons.check),
              label: Text(t('cart.take_qty', {'qty': formatQty('${g['qty']}'), 'uom': g['uom'] ?? ''}).toUpperCase()),
            )
          : null,
    );
  }

  Widget _line(String key, String place, String sku, String name, String qty, String uom, {bool selected = false}) {
    final c = context.stowColors;
    return ListCard(
      key: Key(key),
      trailing: QtyHero(formatQty(qty), uom, size: 28),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(place, style: monoStyle(context, 24, selected ? c.package : c.locationText)),
        if (sku.isNotEmpty)
          Text.rich(
            TextSpan(children: [
              TextSpan(text: sku, style: monoStyle(context, 16, c.articleText)),
              TextSpan(text: '  $name'),
            ]),
            maxLines: 2,
            overflow: TextOverflow.ellipsis,
            style: const TextStyle(fontSize: 15),
          ),
      ]),
    );
  }
}
