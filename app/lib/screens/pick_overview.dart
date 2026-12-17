import 'package:flutter/material.dart';

import '../app_scope.dart';
import '../strings.dart';
import '../theme/activity.dart';
import '../theme/stow_theme.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';

num _num(Object? x) => num.tryParse('${x ?? 0}') ?? 0;

String _end(String sscc) => sscc.length > 4 ? '…${sscc.substring(sscc.length - 4)}' : sscc;

/// A closed parcel the picker wants to open again from the overview (design/17 V-O2 → V-B6).
typedef Reopen = ({int parcelId, String sscc});

/// The order at a glance, from a tap on its header while picking (design/17 2.7): how far it is ("7 of 12 lines
/// done") and what is still missing where (V-O3), its parcels — open, closed — with pieces and items (V-O1); a tap
/// on a parcel shows what is in it (V-O2). Pops with a [Reopen] when a closed parcel is to be opened again.
class PickOverviewScreen extends StatefulWidget {
  const PickOverviewScreen({super.key, required this.orderId, required this.title});

  final int orderId;
  final String title;

  @override
  State<PickOverviewScreen> createState() => _PickOverviewScreenState();
}

class _PickOverviewScreenState extends State<PickOverviewScreen> {
  Map<String, dynamic>? _order;
  String? _error;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_order == null && _error == null) _load();
  }

  Future<void> _load() async {
    final t = App.of(context).t;
    try {
      final r = await withSession(context, (s) => s.api!.get('/v1/outbound-orders/${widget.orderId}', token: s.token));
      if (mounted) {
        setState(() {
          _order = r;
          _error = null;
        });
      }
    } catch (e) {
      if (mounted) setState(() => _error = errorText(t, e));
    }
  }

  @override
  Widget build(BuildContext context) {
    final t = App.of(context).t;
    final o = _order;
    return Scaffold(
      appBar: AppBar(
        title: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text(t('ov.title'), style: const TextStyle(fontSize: 13, fontWeight: FontWeight.w600)),
          Text(widget.title, style: const TextStyle(fontSize: 19, fontWeight: FontWeight.w800)),
        ]),
        bottom: PreferredSize(
          preferredSize: const Size.fromHeight(StowSizes.progressBar),
          child: o == null && _error == null
              ? const LinearProgressIndicator()
              : const SizedBox(height: StowSizes.progressBar),
        ),
      ),
      body: o == null
          ? (_error == null
              ? const SizedBox.shrink()
              : ListView(padding: const EdgeInsets.all(16), children: [
                  EmptyState(icon: Icons.wifi_off, title: _error!),
                  FilledButton.icon(onPressed: _load, icon: const Icon(Icons.refresh), label: Text(t('common.retry'))),
                ]))
          : RefreshIndicator(
              onRefresh: _load,
              child: ListView(
                physics: const AlwaysScrollableScrollPhysics(),
                padding: EdgeInsets.all(isCompact(context) ? 8 : 16),
                children: [..._note(t, o), ..._progress(context, t, o), ..._parcels(context, t, o)],
              ),
            ),
    );
  }

  /// The order's note from the ERP (P1.2), first: here it can be read again after the panel at the opening.
  List<Widget> _note(T t, Map<String, dynamic> o) {
    final note = '${o['note'] ?? ''}'.trim();
    if (note.isEmpty) return const [];
    return [
      Card(
        child: Padding(
          padding: const EdgeInsets.all(12),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Row(children: [
              const Icon(Icons.sticky_note_2, size: 20),
              const SizedBox(width: 6),
              Text(t('pick.note_title'), style: const TextStyle(fontSize: 15, fontWeight: FontWeight.w700)),
            ]),
            const SizedBox(height: 4),
            Text(note, key: const Key('ov.note'), style: const TextStyle(fontSize: 17, height: 1.3)),
          ]),
        ),
      ),
      const SizedBox(height: 8),
    ];
  }

  /// V-O3: lines done of all, then each line still missing with the places it is to be picked from.
  List<Widget> _progress(BuildContext context, T t, Map<String, dynamic> o) {
    final c = context.stowColors;
    final muted = Theme.of(context).colorScheme.onSurfaceVariant;
    final lines = [
      for (final l in (o['lines'] as List? ?? const []).cast<Map<String, dynamic>>())
        if (l['status'] != 'cancelled') l,
    ];
    num rest(Map<String, dynamic> l) => _num(l['qty_ordered']) - _num(l['qty_picked']) - _num(l['qty_short']);
    final missing = [for (final l in lines) if (rest(l) > 0) l];
    final short = lines.where((l) => _num(l['qty_short']) > 0).length;
    final allocs = (o['allocations'] as List? ?? const []).cast<Map<String, dynamic>>();
    return [
      Text(t('ov.done', {'done': lines.length - missing.length, 'total': lines.length}),
          key: const Key('ov.progress'), style: const TextStyle(fontSize: 22, fontWeight: FontWeight.w800)),
      if (short > 0)
        Text(t('ov.short', {'n': short}),
            key: const Key('ov.short'), style: TextStyle(fontSize: 15, fontWeight: FontWeight.w700, color: c.warn)),
      const SizedBox(height: 8),
      if (missing.isEmpty)
        Text(t('ov.all_done'), style: TextStyle(fontSize: 16, color: c.done, fontWeight: FontWeight.w700))
      else ...[
        Text(t('ov.missing'), style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w700)),
        for (final l in missing)
          Padding(
            key: Key('ov.line.${l['line_id']}'),
            padding: const EdgeInsets.symmetric(vertical: 6),
            child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Expanded(
                child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  Text('${l['item_name'] ?? l['sku'] ?? l['erp_item_code']}',
                      style: const TextStyle(fontSize: 16, fontWeight: FontWeight.w600)),
                  Text('${l['sku'] ?? l['erp_item_code']}', style: monoStyle(context, 13, muted)),
                  Builder(builder: (context) {
                    final places = {
                      for (final a in allocs)
                        if (a['line_id'] == l['line_id'] && _num(a['qty']) > _num(a['picked_qty']) + _num(a['short_qty']))
                          '${a['location_code']}',
                    };
                    return places.isEmpty
                        ? Text(t('ov.no_place'), style: TextStyle(fontSize: 14, color: c.warn))
                        : Text(places.join(' · '), style: monoStyle(context, 16, c.locationText));
                  }),
                ]),
              ),
              Text('${formatQty('${rest(l)}')} ${l['uom'] ?? ''}',
                  style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w800)),
            ]),
          ),
      ],
      const Divider(height: 28),
    ];
  }

  /// V-O1: the parcels of the order (cancelled ones not), open first; a tap shows the content (V-O2).
  List<Widget> _parcels(BuildContext context, T t, Map<String, dynamic> o) {
    final c = context.stowColors;
    final muted = Theme.of(context).colorScheme.onSurfaceVariant;
    final parcels = [
      for (final p in (o['parcels'] as List? ?? const []).cast<Map<String, dynamic>>())
        if (p['status'] != 'cancelled') p,
    ]..sort((a, b) => (a['status'] == 'open' ? 0 : 1).compareTo(b['status'] == 'open' ? 0 : 1));
    return [
      Text(t('ov.parcels'), style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w700)),
      const SizedBox(height: 6),
      if (parcels.isEmpty) Text(t('ov.no_parcels'), style: TextStyle(fontSize: 15, color: muted)),
      for (final p in parcels)
        ListCard(
          key: Key('ov.parcel.${p['sscc']}'),
          muted: p['status'] != 'open',
          leading: Icon(p['status'] == 'open' ? Icons.inventory_2 : Icons.inventory, color: c.package),
          onTap: () async {
            final r = await Navigator.push<Reopen>(
                context,
                stowRoute(context,
                    (_) => ParcelContentScreen(sscc: '${p['sscc']}', orderId: widget.orderId)));
            if (r != null && context.mounted) Navigator.pop(context, r);
          },
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Wrap(spacing: 8, crossAxisAlignment: WrapCrossAlignment.center, children: [
              Text(_end('${p['sscc']}'), style: monoStyle(context, 20)),
              Text(
                t(switch (p['status']) { 'open' => 'ov.open', 'shipped' => 'ov.shipped', _ => 'ov.closed' }),
                style: TextStyle(
                    fontSize: 15,
                    fontWeight: FontWeight.w800,
                    color: p['status'] == 'open' ? c.done : muted),
              ),
            ]),
            Text(t('ov.parcel_sum', {'units': formatQty('${p['units'] ?? 0}'), 'items': p['item_count'] ?? 0}),
                style: TextStyle(fontSize: 14, color: muted)),
          ]),
        ),
    ];
  }
}

/// What is in one parcel (design/17 V-O2); a closed parcel of the order can be opened again from here (V-B6).
class ParcelContentScreen extends StatefulWidget {
  const ParcelContentScreen({super.key, required this.sscc, required this.orderId});

  final String sscc;
  final int orderId;

  @override
  State<ParcelContentScreen> createState() => _ParcelContentScreenState();
}

class _ParcelContentScreenState extends State<ParcelContentScreen> {
  Map<String, dynamic>? _p;
  String? _error;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_p == null && _error == null) _load();
  }

  Future<void> _load() async {
    final t = App.of(context).t;
    try {
      final r = await withSession(context, (s) => s.api!.get('/v1/parcels/${widget.sscc}', token: s.token));
      if (mounted) {
        setState(() {
          _p = r;
          _error = null;
        });
      }
    } catch (e) {
      if (mounted) setState(() => _error = errorText(t, e));
    }
  }

  @override
  Widget build(BuildContext context) {
    final t = App.of(context).t;
    final p = _p;
    final muted = Theme.of(context).colorScheme.onSurfaceVariant;
    final content = (p?['content'] as List? ?? const []).cast<Map<String, dynamic>>();
    final canReopen = p != null && p['status'] == 'closed' && p['outbound_order_id'] == widget.orderId;
    return Scaffold(
      appBar: AppBar(title: Text('${t('pick.l.parcel')} ${_end(widget.sscc)}')),
      body: p == null
          ? (_error == null
              ? const LinearProgressIndicator()
              : ListView(padding: const EdgeInsets.all(16), children: [
                  EmptyState(icon: Icons.wifi_off, title: _error!),
                  FilledButton.icon(onPressed: _load, icon: const Icon(Icons.refresh), label: Text(t('common.retry'))),
                ]))
          : ListView(padding: EdgeInsets.all(isCompact(context) ? 8 : 16), children: [
              Text(widget.sscc, style: monoStyle(context, 15, muted)),
              const SizedBox(height: 8),
              if (content.isEmpty) Text(t('ov.empty_parcel'), style: TextStyle(fontSize: 16, color: muted)),
              for (final s in content)
                Padding(
                  key: Key('ov.content.${s['stock_id']}'),
                  padding: const EdgeInsets.symmetric(vertical: 6),
                  child: Row(children: [
                    Expanded(
                      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                        Text('${s['item_name'] ?? s['sku']}',
                            style: const TextStyle(fontSize: 16, fontWeight: FontWeight.w600)),
                        Text('${s['sku']}', style: monoStyle(context, 13, muted)),
                      ]),
                    ),
                    Text('${formatQty('${s['qty']}')} ${s['uom'] ?? ''}'.trim(),
                        style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w800)),
                  ]),
                ),
            ]),
      bottomNavigationBar: canReopen
          ? SafeArea(
              child: Padding(
                padding: const EdgeInsets.all(16),
                child: FilledButton.icon(
                  key: const Key('ov.reopen'),
                  onPressed: () => Navigator.pop<Reopen>(
                      context, (parcelId: p['parcel_id'] as int, sscc: '${p['sscc']}'.trim())),
                  icon: const Icon(Icons.lock_open),
                  label: Text(t('pick.reopen_yes').toUpperCase()),
                ),
              ),
            )
          : null,
    );
  }
}
