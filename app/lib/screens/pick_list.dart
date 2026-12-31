import 'package:flutter/material.dart';

import '../app_scope.dart';
import '../scan.dart';
import '../strings.dart';
import '../theme/stow_theme.dart';
import '../widgets/scan_bar.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';
import '../theme/activity.dart';
import 'pick_order.dart';

/// One place of a picking task (row of GET /v1/work/pick), in the order of the walk through the warehouse.
class PickRow {
  const PickRow({
    required this.taskId,
    required this.orderId,
    required this.docNo,
    required this.sku,
    required this.itemName,
    required this.uom,
    required this.placeCode,
    required this.locationCode,
    required this.qty,
    required this.later,
    this.itemId = 0,
    this.locationId = 0,
    this.packQty,
    this.critical = false,
    this.lineNote,
  });

  final int taskId;
  final int orderId;
  final int itemId;
  final int locationId;
  final String docNo;
  final String sku;
  final String itemName;
  final String uom;
  final String placeCode;
  final String locationCode;
  final String qty;
  final bool later;

  /// Pieces in one pack (V-P1); null = the item is not packed by more pieces.
  final num? packQty;

  /// A critical item asks once more before the count is confirmed: pieces, not packs? (V-P2)
  final bool critical;

  /// The ERP's note on this line of the order (P1.4), shown on the task card; null = none.
  final String? lineNote;

  /// The same row with [qty] left to pick.
  PickRow withQty(String qty) => PickRow(
        taskId: taskId,
        orderId: orderId,
        docNo: docNo,
        sku: sku,
        itemName: itemName,
        uom: uom,
        placeCode: placeCode,
        locationCode: locationCode,
        qty: qty,
        later: later,
        itemId: itemId,
        locationId: locationId,
        packQty: packQty,
        critical: critical,
        lineNote: lineNote,
      );

  static PickRow fromJson(Map<String, dynamic> j) => PickRow(
        taskId: j['task_id'] as int,
        orderId: j['order_id'] as int,
        docNo: '${j['erp_doc_no'] ?? j['order_id']}',
        sku: '${j['sku']}',
        itemName: '${j['item_name'] ?? ''}',
        uom: '${j['uom'] ?? ''}',
        placeCode: '${j['place_code'] ?? j['location_code'] ?? ''}',
        locationCode: '${j['location_code'] ?? ''}',
        qty: formatQty('${j['qty_to_pick']}'),
        later: j['later_at'] != null,
        itemId: j['item_id'] as int? ?? 0,
        locationId: j['location_id'] as int? ?? 0,
        packQty: num.tryParse('${j['pack_qty']}'),
        critical: j['critical'] == true,
        lineNote: (j['line_note'] as String?)?.trim().isEmpty ?? true ? null : (j['line_note'] as String).trim(),
      );
}

/// One order to pick (row of GET /v1/work/pick/orders): its places come only after the tap.
class PickOrderRow {
  const PickOrderRow({
    required this.orderId,
    required this.docNo,
    required this.firstPlace,
    required this.places,
    required this.later,
    required this.mine,
    required this.units,
    this.customer,
    this.openParcel,
    this.urgent = false,
    this.split = false,
    this.pickArea,
    this.help = false,
    this.pickers = const [],
    this.done = false,
  });

  /// picked, only its parcel is still open: it stays here until the parcel is closed (test #70 R2)
  final bool done;

  final bool split; // one part of an order picked in parts (V-D2): only the places of [pickArea]
  final String? pickArea; // area of the part, null = the main area
  final bool help; // another picker's started order offered for help (V-D5)
  final List<String> pickers; // who picks it already (help)

  /// pick_area for /work/pick and open_parcel: '' = the main area; null = the whole order as before
  String? get areaParam => split || help ? (pickArea ?? '') : null;

  final String? openParcel; // label of my open parcel of a started order (V-L3)
  final bool urgent; // a priority order (V-L4)

  final int orderId;
  final String docNo;
  final String? customer; // whom it goes to (name from the ERP): the picker knows the order by it, not the number
  final String firstPlace;
  final int places;
  final int later;
  final bool mine;
  final List<(String, String)> units; // (quantity, unit)

  static PickOrderRow fromJson(Map<String, dynamic> j) => PickOrderRow(
        orderId: j['order_id'] as int,
        docNo: '${j['erp_doc_no'] ?? j['order_id']}',
        customer: (j['customer'] as String?)?.trim().isEmpty ?? true ? null : (j['customer'] as String).trim(),
        firstPlace: '${j['first_place'] ?? ''}',
        places: j['places'] as int,
        later: j['later'] as int? ?? 0,
        mine: j['mine'] == true,
        openParcel: (j['open_parcel'] as String?)?.length == 18 ? j['open_parcel'] as String : null,
        urgent: j['urgent'] == true,
        split: j['split'] == true,
        pickArea: j['pick_area'] as String?,
        help: j['help'] == true,
        pickers: [for (final p in (j['pickers'] as List? ?? const [])) if (p != null) '$p'],
        done: j['done'] == true,
        units: [
          for (final u in (j['units'] as List? ?? const []))
            (formatQty('${(u as Map<String, dynamic>)['qty']}'), '${u['uom'] ?? ''}'),
        ],
      );
}

/// What to pick: one card per order (pilot 16.12.: hundreds of place cards are no list to choose from), my started
/// order first; the places of an order come after the tap.
class PickListScreen extends StatefulWidget {
  const PickListScreen({super.key});

  @override
  State<PickListScreen> createState() => _PickListScreenState();
}

class _PickListScreenState extends State<PickListScreen> with ScanListener {
  List<PickOrderRow>? _rows;
  String? _error;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_rows == null && _error == null) _load();
  }

  Future<void> _load() async {
    final t = App.of(context).t;
    try {
      final r = await withSession(context, (s) => s.api!.get('/v1/work/pick/orders', token: s.token));
      if (!mounted) return;
      setState(() {
        _rows = [for (final x in r['rows'] as List) PickOrderRow.fromJson(x as Map<String, dynamic>)];
        _error = null;
      });
    } catch (e) {
      if (mounted) setState(() => _error = errorText(t, e));
    }
  }

  /// A scan here picks nothing — but it must not vanish without a word (pilot 16.12.: parcel labels scanned on the
  /// list, five times nothing happened): the label belongs inside the order.
  @override
  void onScan(Scan scan) {
    final t = App.of(context).t;
    final text = t(ssccOf(scan.code.trim()) != null ? 'pick.label_first' : 'pick.list_scan');
    sayNotHere(context, text);
  }

  @override
  Widget build(BuildContext context) {
    final t = App.of(context).t;
    final rows = _rows;
    Widget body;
    FilledButton? primary;
    if (_error != null && rows == null) {
      body = ListView(padding: const EdgeInsets.all(16), children: [
        EmptyState(icon: Icons.wifi_off, title: _error!),
      ]);
      primary = FilledButton.icon(onPressed: _load, icon: const Icon(Icons.refresh), label: Text(t('common.retry')));
    } else if (rows == null) {
      body = const SizedBox.shrink();
    } else if (rows.isEmpty) {
      body = RefreshIndicator(
        onRefresh: _load,
        child: ListView(physics: const AlwaysScrollableScrollPhysics(), padding: const EdgeInsets.all(16), children: [
          EmptyState(icon: Icons.shopping_basket_outlined, title: t('pick.empty'), text: t('pick.empty_hint')),
        ]),
      );
      primary = FilledButton.icon(
          onPressed: _load, icon: const Icon(Icons.refresh), label: Text(t('common.refresh').toUpperCase()));
    } else {
      body = RefreshIndicator(
        onRefresh: _load,
        child: ListView(
          physics: const AlwaysScrollableScrollPhysics(),
          padding: const EdgeInsets.all(16),
          children: [
            ListHeader(t.n('pick.docs', rows.length)),
            for (final r in rows) _tile(context, t, r),
          ],
        ),
      );
    }
    return Scaffold(
      appBar: AppBar(
        title: Text(t('pick.title')),
        actions: [IconButton(tooltip: t('common.refresh'), icon: const Icon(Icons.refresh), onPressed: _load)],
        bottom: PreferredSize(
          preferredSize: const Size.fromHeight(StowSizes.progressBar),
          child: rows == null && _error == null ? const LinearProgressIndicator() : const SizedBox(height: StowSizes.progressBar),
        ),
      ),
      body: body,
      bottomNavigationBar: primary == null
          ? null
          : SafeArea(child: Padding(padding: const EdgeInsets.all(16), child: primary)),
    );
  }

  Widget _tile(BuildContext context, T t, PickOrderRow r) {
    final muted = Theme.of(context).colorScheme.onSurfaceVariant;
    final c = context.stowColors;
    final one = r.units.length == 1 ? r.units.first : null;
    final danger = Theme.of(context).colorScheme.error;
    return ListCard(
      // a part has its own card (V-D2): the key also names the area
      key: Key(r.split ? 'pick.order.${r.orderId}.${r.pickArea ?? ''}' : 'pick.order.${r.orderId}'),
      accent: r.urgent ? danger : null,
      onTap: () async {
        await Navigator.push(
            context,
            stowRoute(
                context,
                (_) => PickOrderScreen(
                    orderId: r.orderId, docNo: r.docNo, customer: r.customer, pickArea: r.areaParam)));
        if (mounted) _load();
      },
      trailing: one == null ? null : QtyHero(one.$1, one.$2, size: 30),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        // V-L4: the word and the icon say it also without colour (a grey screen, a colour-blind picker)
        if (r.urgent)
          Container(
            key: Key('pick.urgent.${r.orderId}'),
            margin: const EdgeInsets.only(bottom: 4),
            padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
            decoration: BoxDecoration(color: danger, borderRadius: BorderRadius.circular(4)),
            child: Row(mainAxisSize: MainAxisSize.min, children: [
              Icon(Icons.priority_high, size: 18, color: Theme.of(context).colorScheme.onError),
              // the Zebra beside a big quantity ("10 ks") leaves ~110 dp: the word shrinks a little, not cut off
              Flexible(
                child: FittedBox(
                  fit: BoxFit.scaleDown,
                  child: Text(t('pick.urgent').toUpperCase(),
                      style: TextStyle(
                          fontSize: 15, fontWeight: FontWeight.w900, letterSpacing: 1,
                          color: Theme.of(context).colorScheme.onError)),
                ),
              ),
            ]),
          ),
        // Wrap, not Row: the marks go to the next line in a long language (pl, uk) instead of off the card
        Wrap(spacing: 8, crossAxisAlignment: WrapCrossAlignment.center, children: [
          // paper test 16.12.: the number says nothing to the picker — the customer is big, the number small under it
          Text(r.customer ?? r.docNo,
              key: Key('pick.order_title.${r.orderId}'),
              style: const TextStyle(fontSize: 22, fontWeight: FontWeight.w800)),
          // V-L3: which box the started order goes on in — "started · parcel …0100"
          if (r.done && r.openParcel != null)
            _mark(Icons.inventory, t('pick.done_parcel', {'sscc': '…${r.openParcel!.substring(r.openParcel!.length - 4)}'}),
                c.warn)
          else if (r.mine)
            _mark(
                Icons.play_circle,
                r.openParcel == null
                    ? t('pick.started')
                    : t('pick.started_parcel', {'sscc': '…${r.openParcel!.substring(r.openParcel!.length - 4)}'}),
                c.done),
          if (r.later > 0) _mark(Icons.schedule, t('pick.later'), c.warn),
          // V-D2: which part of the order this card is; V-D5: someone else's order to help with
          if (r.split)
            _mark(Icons.call_split, r.pickArea == null ? t('pick.area_main') : t('pick.area', {'area': r.pickArea!}),
                c.locationText),
          if (r.help)
            _mark(Icons.group_add, t('pick.help', {'who': r.pickers.isEmpty ? '?' : r.pickers.join(', ')}), c.warn),
        ]),
        if (r.customer != null) Text(r.docNo, style: monoStyle(context, 14, muted)),
        if (!r.done) Wrap(crossAxisAlignment: WrapCrossAlignment.end, children: [
          Text('${t('pick.first_place')} ', style: TextStyle(fontSize: 14, color: muted)),
          Text(r.firstPlace, style: monoStyle(context, 18, c.locationText)),
        ]),
        Text(
          r.done
              ? t('pick.done_close_hint')
              : [t('pick.left', {'n': r.places}), if (one == null) for (final u in r.units) '${u.$1} ${u.$2}'].join(' · '),
          style: TextStyle(fontSize: 14, color: muted),
        ),
      ]),
    );
  }

  Widget _mark(IconData icon, String text, Color color) => Row(mainAxisSize: MainAxisSize.min, children: [
        Icon(icon, size: 18, color: color),
        Flexible(child: Text(' $text', style: TextStyle(fontSize: 14, fontWeight: FontWeight.w700, color: color))),
      ]);
}
