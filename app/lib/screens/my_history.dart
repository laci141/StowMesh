import 'package:flutter/material.dart';

import '../app_scope.dart';
import '../scan.dart';
import '../theme/activity.dart';
import '../theme/stow_theme.dart';
import '../widgets/scan_bar.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';
import 'parcel_check.dart';

/// My history today (Peter 18.12.): what the logged-in person did since midnight, the newest first — picked pieces,
/// closed parcels with their goods (a check of the parcel straight from here), "Not found" and less on the place,
/// receiving, putaway, counts, issues and loans. Only his own work and only to look at: nothing changes here.
class MyHistoryScreen extends StatefulWidget {
  const MyHistoryScreen({super.key});

  @override
  State<MyHistoryScreen> createState() => _MyHistoryScreenState();
}

class _MyHistoryScreenState extends State<MyHistoryScreen> with ScanListener, WorkSteps {
  List<Map<String, dynamic>>? _rows;
  bool _more = false;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_rows == null && !busy) _load();
  }

  Future<void> _load() async {
    busy = true; // no setState: also called from didChangeDependencies
    try {
      final now = DateTime.now();
      final midnight = DateTime(now.year, now.month, now.day).toUtc().toIso8601String();
      final r = await withSession(
          context, (s) => s.api!.get('/v1/work/my-history', token: s.token, query: {'since': midnight}));
      if (!mounted) return;
      setState(() {
        _rows = (r['rows'] as List).cast<Map<String, dynamic>>();
        _more = r['more'] == true;
      });
    } catch (e) {
      fail(e);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Future<void> retry() => guard(_load);

  @override
  void onScan(Scan scan) => sayNotHere(context, t('hist.scan_none'));

  static String _end(Object? sscc) {
    final s = '${sscc ?? ''}';
    return s.length > 4 ? '…${s.substring(s.length - 4)}' : s;
  }

  static String _time(Object? at) {
    final d = DateTime.tryParse('${at ?? ''}')?.toLocal();
    if (d == null) return '';
    return '${d.hour.toString().padLeft(2, '0')}:${d.minute.toString().padLeft(2, '0')}';
  }

  Future<void> _check(String sscc) async {
    final theme = StowActivity.pick.theme(Theme.of(context));
    await Navigator.push(
      context,
      MaterialPageRoute<void>(builder: (_) => Theme(data: theme, child: ParcelCheckScreen(sscc: sscc))),
    );
  }

  @override
  Widget build(BuildContext context) {
    final rows = _rows;
    return WorkScaffold(
      title: t('hist.title'),
      busy: busy,
      error: error,
      actions: [
        IconButton(
            key: const Key('hist.refresh'),
            tooltip: t('common.refresh'),
            icon: const Icon(Icons.refresh),
            onPressed: busy ? null : () => guard(_load)),
      ],
      messages: messages(Theme.of(context)),
      body: rows == null
          ? const SizedBox()
          : rows.isEmpty
              ? EmptyState(key: const Key('hist.empty'), icon: Icons.history, title: t('hist.empty'))
              : ListView(
                  key: const Key('hist.list'),
                  padding: const EdgeInsets.all(StowSizes.screenPadding),
                  children: [
                    for (final r in rows) _row(r),
                    if (_more)
                      Padding(
                        padding: const EdgeInsets.only(top: 8),
                        child: Text(t('hist.more', {'n': rows.where((r) => r['type'] == 'move').length}),
                            key: const Key('hist.more')),
                      ),
                  ],
                ),
    );
  }

  Widget _row(Map<String, dynamic> r) => switch (r['type']) {
        'parcel' => _parcel(r),
        'signal' => _line(
            Key('hist.signal.${r['id']}'),
            Icons.report_problem_outlined,
            context.stowColors.warn,
            t('hist.s.${r['kind']}'),
            r['at'],
            [
              if (r['sku'] != null) '${r['sku']} · ${r['item_name'] ?? ''}',
              '${r['place_code'] ?? r['location_code'] ?? ''}',
            ],
          ),
        _ => _move(r),
      };

  Widget _move(Map<String, dynamic> r) {
    final kind = '${r['kind']}';
    final from = r['from_place_code'], to = r['to_place_code'];
    final places = [if (from != null) '$from', if (to != null) '$to'].join(' → ');
    return _line(
      Key('hist.move.${r['id']}'),
      _icons[kind] ?? Icons.swap_horiz,
      Theme.of(context).colorScheme.primary,
      t('hist.k.$kind'),
      r['at'],
      [
        '${r['sku']} · ${r['item_name'] ?? ''}',
        [
          '${formatQty('${r['qty']}')} ${r['uom'] ?? ''}',
          if (places.isNotEmpty) places,
          if (r['doc_no'] != null) '${r['doc_no']}',
          if (r['sscc'] != null) '${t('pick.l.parcel')} ${_end(r['sscc'])}',
        ].join(' · '),
      ],
    );
  }

  static const _icons = {
    'pick': Icons.shopping_basket_outlined,
    'unpick': Icons.undo,
    'receipt': Icons.local_shipping_outlined,
    'unreceive': Icons.undo,
    'putaway': Icons.forklift,
    'tag': Icons.inventory_2_outlined,
    'count': Icons.checklist,
    'ship': Icons.outbox,
    'issue': Icons.outbox_outlined,
    'lend': Icons.handyman_outlined,
    'lend_return': Icons.assignment_return_outlined,
    'return': Icons.assignment_return_outlined,
  };

  Widget _line(Key key, IconData icon, Color color, String title, Object? at, List<String> lines) => Card(
        key: key,
        child: Padding(
          padding: const EdgeInsets.fromLTRB(12, 10, 12, 10),
          child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Icon(icon, size: 30, color: color),
            const SizedBox(width: 12),
            Expanded(
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(title, style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w800)),
                for (final l in lines)
                  if (l.trim().isNotEmpty) Text(l, maxLines: 2, overflow: TextOverflow.ellipsis),
              ]),
            ),
            Text(_time(at), style: const TextStyle(fontSize: 16, fontWeight: FontWeight.w700)),
          ]),
        ),
      );

  Widget _parcel(Map<String, dynamic> r) {
    final s = App.of(context).session;
    final sscc = '${r['sscc']}';
    final here = r['parcel_status'] == 'open' || r['parcel_status'] == 'closed';
    final goods = (r['goods'] as List? ?? const []).cast<Map<String, dynamic>>();
    return Card(
      key: Key('hist.parcel.$sscc'),
      child: Padding(
        padding: const EdgeInsets.fromLTRB(12, 10, 12, 10),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Icon(Icons.inventory_2, size: 30, color: context.stowColors.done),
            const SizedBox(width: 12),
            Expanded(
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text('${t('hist.parcel')} ${_end(sscc)}',
                    style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w800)),
                Text([
                  if (r['doc_no'] != null) '${r['doc_no']}',
                  if (r['parcel_status'] == 'shipped') t('hist.shipped'),
                ].join(' · ')),
              ]),
            ),
            Text(_time(r['at']), style: const TextStyle(fontSize: 16, fontWeight: FontWeight.w700)),
          ]),
          for (final g in goods)
            Padding(
              padding: const EdgeInsets.only(left: 42, top: 2),
              child: Text('${g['sku']}  ${formatQty('${g['qty']}')} ${g['uom'] ?? ''}', style: monoStyle(context, 16)),
            ),
          if (here && s.can('finish_parcel_check'))
            Align(
              alignment: Alignment.centerRight,
              child: OutlinedButton.icon(
                key: Key('hist.check.$sscc'),
                onPressed: blocked ? null : () => _check(sscc),
                icon: const Icon(Icons.fact_check_outlined),
                label: Text(t('hist.check')),
              ),
            ),
        ]),
      ),
    );
  }
}
