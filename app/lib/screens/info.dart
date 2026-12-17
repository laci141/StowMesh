import 'package:flutter/material.dart';

import '../app_scope.dart';
import '../scan.dart';
import '../widgets/scan_bar.dart';
import '../theme/activity.dart';
import '../theme/stow_theme.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';
import 'item_detail.dart';

/// Info (P3.2): scan goods or a place and see where the goods lie and how many, or what lies on the
/// place, with the last movements. Goods are found by any of their codes (SKU, EAN, ERP code, OE, TecDoc … —
/// P3.3); a code of several goods offers them to choose. A tap on a place shows the place, a tap on goods the
/// goods, a tap on the name the photos and codes. Only reading — nothing is written.
class InfoScreen extends StatefulWidget {
  const InfoScreen({super.key});

  @override
  State<InfoScreen> createState() => _InfoScreenState();
}

const _moveLimit = 10;

class _InfoScreenState extends State<InfoScreen> with ScanListener, WorkSteps {
  List<Map<String, dynamic>>? _choices; // a code of several goods
  String? _choiceCode;
  Map<String, dynamic>? _item; // item_id, sku, name, uom, matched_kind
  Map<String, dynamic>? _place; // location row of /v1/locations (a place or a tag)
  List<Map<String, dynamic>> _stock = const [];
  List<Map<String, dynamic>> _moves = const [];

  Future<Map<String, dynamic>> _get(String path, Map<String, Object?> query) =>
      withSession(context, (s) => s.api!.get(path, token: s.token, query: query));

  static List<Map<String, dynamic>> _rows(Map<String, dynamic> r) => (r['rows'] as List).cast<Map<String, dynamic>>();

  @override
  Future<void> retry() async {}

  @override
  void onScan(Scan scan) {
    if (busy) return;
    final code = scan.code.trim();
    if (code.isNotEmpty) guard(() => _lookup(code));
  }

  Future<void> _lookup(String code) async {
    final found = await Future.wait([
      _get('/v1/locations', {'code': code.toUpperCase()}),
      _get('/v1/items/search', {'code': code}),
    ]);
    final places = _rows(found[0]);
    final place = places.where((l) => l['kind'] != 'tag').firstOrNull ?? places.firstOrNull;
    if (place != null) return _showPlace({...place, 'code': found[0]['code'] ?? place['code']});
    final items = _rows(found[1]);
    if (items.isEmpty) return fail(t('info.unknown', {'code': code}));
    if (items.length == 1) return _showItem(items.single);
    setState(() {
      _choices = items;
      _choiceCode = code;
      _item = _place = null;
    });
    ok();
  }

  Future<void> _showItem(Map<String, dynamic> it) async {
    final r = await Future.wait([
      _get('/v1/stock', {'item_id': it['item_id'], 'limit': 500}),
      _get('/v1/movements', {'item_id': it['item_id'], 'limit': _moveLimit}),
    ]);
    setState(() {
      _item = it;
      _place = null;
      _choices = null;
      _stock = _rows(r[0])..sort((a, b) => '${a['place_code']}'.compareTo('${b['place_code']}'));
      _moves = _rows(r[1]);
    });
    ok();
  }

  Future<void> _showPlace(Map<String, dynamic> loc) async {
    final tag = loc['kind'] == 'tag';
    final r = await Future.wait([
      _get('/v1/stock', {tag ? 'tag_code' : 'location_code': loc['code'], 'limit': 500}),
      _get('/v1/movements', {'location_id': loc['location_id'], 'limit': _moveLimit}),
    ]);
    setState(() {
      _place = loc;
      _item = null;
      _choices = null;
      _stock = _rows(r[0])..sort((a, b) => '${a['sku']}'.compareTo('${b['sku']}'));
      _moves = _rows(r[1]);
    });
    ok();
  }

  void _tapPlace(String code) => guard(() async {
        final r = await _get('/v1/locations', {'code': code});
        final loc = _rows(r).where((l) => l['kind'] != 'tag').firstOrNull;
        if (loc == null) return fail(t('pick.unknown_place', {'code': code}));
        await _showPlace(loc);
      });

  void _tapItem(Map<String, dynamic> s) => guard(() => _showItem(
      {'item_id': s['item_id'], 'sku': s['sku'], 'name': s['item_name'] ?? s['name'], 'uom': s['uom']}));

  static num _n(Object? v) => num.tryParse('${v ?? 0}') ?? 0;

  /// What can still be taken from a stock row: nothing when held or not yet confirmed by the ERP.
  static num _free(Map<String, dynamic> s) =>
      s['hold_code'] != null || s['erp_pending'] == true ? 0 : _n(s['qty']) - _n(s['allocated_qty']);

  static String _q(num v) => formatQty(v.toStringAsFixed(3));

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final small = isCompact(context);
    return WorkScaffold(
      title: t('info.title'),
      busy: busy,
      error: error,
      messages: messages(theme),
      scanBar: ScanBar(
          prompt: t('info.scan'), kind: ScanKind.article, label: t('info.scan').toUpperCase(), title: '',
          hint: t('info.hint')),
      body: ListView(
        key: const Key('info.list'),
        padding: EdgeInsets.all(small ? 8 : StowSizes.screenPadding),
        children: [
          if (_choices != null) ..._choiceList(),
          if (_item != null) ..._itemView(),
          if (_place != null) ..._placeView(),
          if (_item != null || _place != null) ..._moveList(),
        ],
      ),
    );
  }

  List<Widget> _choiceList() => [
        Text(t('info.choose', {'code': _choiceCode}), key: const Key('info.choose'),
            style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w700)),
        const SizedBox(height: 8),
        for (final it in _choices!)
          Card(
            child: ListTile(
              key: Key('info.choice.${it['item_id']}'),
              title: Text('${it['name']}', style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w700)),
              subtitle: Text('${it['sku']} · ${'${it['matched_kind']}'.toUpperCase()}', style: monoStyle(context, 16)),
              onTap: busy ? null : () => guard(() => _showItem(it)),
            ),
          ),
      ];

  List<Widget> _itemView() {
    final it = _item!;
    final c = context.stowColors;
    final uom = '${it['uom'] ?? ''}';
    final total = _stock.fold<num>(0, (a, s) => a + _n(s['qty']));
    final free = _stock.fold<num>(0, (a, s) => a + _free(s));
    final kind = '${it['matched_kind'] ?? ''}';
    return [
      TaskCard(children: [
        InkWell(
          key: const Key('info.item_name'),
          onTap: () => Navigator.push(context,
              stowRoute(context, (_) => ItemDetailScreen(itemId: it['item_id'] as int, name: '${it['name']}'))),
          child: Row(children: [
            Expanded(child: Text('${it['name']}', style: const TextStyle(fontSize: 22, fontWeight: FontWeight.w800))),
            const Icon(Icons.photo_library_outlined),
          ]),
        ),
        const SizedBox(height: 4),
        Text('${it['sku']}', key: const Key('info.sku'), style: monoStyle(context, 20)),
        if (kind.isNotEmpty && kind != 'sku' && kind != 'barcode')
          Text(t('info.found_by', {'kind': kind.toUpperCase()}), key: const Key('info.found_by'),
              style: const TextStyle(fontSize: 15)),
        const SizedBox(height: 8),
        Text(_stock.isEmpty ? t('info.nowhere') : t('info.total', {'qty': _q(total), 'uom': uom, 'free': _q(free)}),
            key: const Key('info.total'), style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w700)),
      ]),
      if (_stock.isNotEmpty) _head(t('info.where')),
      for (final s in _stock)
        _row(
          key: Key('info.stock.${s['stock_id']}'),
          lead: Text('${s['place_code']}', style: monoStyle(context, 20, c.locationText)),
          sub: _stockNote(s),
          qty: '${formatQty('${s['qty']}')} $uom',
          onTap: s['place_code'] == null ? null : () => _tapPlace('${s['place_code']}'),
        ),
    ];
  }

  List<Widget> _placeView() {
    final loc = _place!;
    final c = context.stowColors;
    final tag = loc['kind'] == 'tag';
    final at = tag ? (loc['parent_code'] ?? _stock.firstOrNull?['place_code']) : null;
    return [
      TaskCard(children: [
        Text('${loc['code']}', key: const Key('info.place'),
            style: context.stowText.locationHero.copyWith(color: c.locationText)),
        if (tag && at != null) Text(t('info.tag_at', {'place': at}), style: const TextStyle(fontSize: 16)),
        const SizedBox(height: 6),
        Text(_stock.isEmpty ? t('info.empty_place') : t('info.place_rows', {'n': _stock.length}),
            key: const Key('info.place_rows'), style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w700)),
      ]),
      for (final s in _stock)
        _row(
          key: Key('info.stock.${s['stock_id']}'),
          lead: Text('${s['item_name']}', maxLines: 2, overflow: TextOverflow.ellipsis,
              style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w700)),
          sub: ['${s['sku']}', ?_stockNote(s)].join(' · '),
          qty: '${formatQty('${s['qty']}')} ${s['uom']}',
          onTap: () => _tapItem(s),
        ),
    ];
  }

  /// Tag, reserved, held — what the bare quantity of a stock row does not say.
  String? _stockNote(Map<String, dynamic> s) {
    final parts = [
      if (s['location_kind'] == 'tag') t('info.on_tag', {'code': s['location_code']}),
      if (_n(s['allocated_qty']) > 0) t('info.reserved', {'qty': formatQty('${s['allocated_qty']}')}),
      if (s['hold_code'] != null) t('info.held', {'code': s['hold_code']}),
    ];
    return parts.isEmpty ? null : parts.join(' · ');
  }

  Widget _head(String text) => Padding(
        padding: const EdgeInsets.fromLTRB(4, 14, 4, 4),
        child: Text(text, style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w800)),
      );

  Widget _row({required Key key, required Widget lead, String? sub, required String qty, VoidCallback? onTap}) =>
      Card(
        key: key,
        margin: const EdgeInsets.symmetric(vertical: 3),
        child: InkWell(
          onTap: busy ? null : onTap,
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
            child: Row(children: [
              Expanded(
                child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  lead,
                  if (sub != null) Text(sub, style: const TextStyle(fontSize: 14)),
                ]),
              ),
              const SizedBox(width: 8),
              Text(qty, style: const TextStyle(fontSize: 20, fontWeight: FontWeight.w900)),
            ]),
          ),
        ),
      );

  List<Widget> _moveList() {
    final byPlace = _place != null;
    return [
      _head(t('info.moves')),
      if (_moves.isEmpty) Text(t('info.no_moves'), key: const Key('info.no_moves')),
      for (final m in _moves)
        Padding(
          key: Key('info.move.${m['movement_id']}'),
          padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 4),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Row(children: [
              Text(_when('${m['occurred_at']}'), style: const TextStyle(fontSize: 14)),
              const SizedBox(width: 8),
              Expanded(
                child: Text(t('info.kind.${m['kind']}'), style: const TextStyle(fontSize: 16, fontWeight: FontWeight.w700)),
              ),
              Text('${formatQty('${m['qty']}')} ${m['uom'] ?? ''}',
                  style: const TextStyle(fontSize: 16, fontWeight: FontWeight.w800)),
            ]),
            Text([
              if (byPlace) '${m['sku']}',
              '${m['from_place_code'] ?? '—'} → ${m['to_place_code'] ?? '—'}',
              if (m['display_name'] != null || m['login'] != null) '${m['display_name'] ?? m['login']}',
            ].join(' · '), style: monoStyle(context, 14)),
          ]),
        ),
    ];
  }

  static String _when(String iso) {
    final d = DateTime.tryParse(iso)?.toLocal();
    if (d == null) return iso;
    String two(int v) => v.toString().padLeft(2, '0');
    return '${d.day}.${d.month}. ${two(d.hour)}:${two(d.minute)}';
  }
}
