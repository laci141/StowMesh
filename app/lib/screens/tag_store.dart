import 'dart:async';

import 'package:flutter/material.dart';

import '../app_scope.dart';
import '../scan.dart';
import '../steps.dart';
import '../theme/activity.dart';
import '../theme/stow_theme.dart';
import '../widgets/scan_bar.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';
import 'new_goods.dart';

/// One stored piece: a tag, or (item = true) a row of an item without a tag — then [tag] is "qty uom · from".
typedef StoredTag = ({String tag, String sku, String name, String place, bool moved, bool item});

/// Storing tagged goods on a place: scan the place once, then every tag lying there — each scan moves the whole tag
/// (its stock and reservations go with it). The place stays until another place is scanned. Tags are recognised by
/// the server (/v1/locations kind tag), so also codes taken over from another system (Z72), not only TG….
class TagStoreScreen extends StatefulWidget {
  const TagStoreScreen({super.key});

  @override
  State<TagStoreScreen> createState() => _TagStoreScreenState();
}

class _TagStoreScreenState extends State<TagStoreScreen> with ScanListener, WorkSteps {
  ({int id, String code})? _place;
  Map<String, dynamic>? _pendingTag; // the tag of the step waiting for "Retry"
  String? _note; // the typed code was corrected (O/0, I/1) — said with the result
  final List<StoredTag> _done = [];
  // Z82: a tag that left the warehouse (issued) and was found on a shelf again — put it back on the place
  Map<String, dynamic>? _issued;
  final _qty = TextEditingController();

  @override
  void dispose() {
    _qty.dispose();
    super.dispose();
  }

  Future<Map<String, dynamic>> _get(String path, Map<String, Object?> query) =>
      withSession(context, (s) => s.api!.get(path, token: s.token, query: query));

  @override
  void onScan(Scan scan) {
    if (blocked) return;
    FocusManager.instance.primaryFocus?.unfocus();
    guard(() => _scan(scan.code.trim().toUpperCase(), typed: scan.manual));
  }

  /// Keypad while a found tag waits: the quantity and Enter = put it back.
  @override
  void onKey(PadKey key) {
    if (blocked || _issued == null) return;
    qtyKey(key, _qty, _return);
  }

  Future<void> _scan(String code, {bool typed = false}) async {
    final r = await _get('/v1/locations', {'code': code, if (typed) 'typed': 'true'});
    final loc = (r['rows'] as List).cast<Map<String, dynamic>>().firstOrNull;
    final issued = r['issued'] as Map<String, dynamic>?;
    final found = '${r['code'] ?? code}';
    _note = r['corrected_from'] != null ? t('ts.corrected', {'typed': code, 'code': found}) : null;
    setState(() => _issued = null); // another scan leaves a found tag waiting
    if (issued != null) {
      final place = _place;
      if (place == null) return fail(t('ts.place_first', {'code': found}));
      suggestQty(_qty, formatQty('${issued['qty']}'));
      setState(() => _issued = issued);
      return warn(_withNote(t('ts.issued_q', {'tag': found, 'place': place.code})));
    }
    if (loc == null) return _notTag(code);
    if (loc['kind'] != 'tag') {
      setState(() => _place = (id: loc['location_id'] as int, code: found));
      return ok(_note);
    }
    final place = _place;
    if (place == null) return fail(t('ts.place_first', {'code': found}));
    if (loc['parent_id'] == place.id) return _stored(loc, place.code, moved: false);
    _pendingTag = loc;
    await _send(WorkStep('tag_move', {'tag_code': found, 'to_location_id': place.id}));
  }

  /// Neither a place nor a tag: an item code (Peter 21.12.: the place once, then only codes) goes to the place, or a
  /// code the warehouse does not know is offered as new goods on this place.
  Future<void> _notTag(String code) async {
    if (isWebLink(code)) return fail(t('scan.web_link'));
    final r = await _get('/v1/items', {'code': code});
    final items = (r['rows'] as List).cast<Map<String, dynamic>>();
    if (items.isNotEmpty) return _item(code, items);
    if (!mounted) return;
    if (!App.of(context).session.can('capture_new_goods')) return fail(t('ts.unknown', {'code': code}));
    unawaited(_askNewGoods(code)); // asked after the scan step, not under its busy bar
  }

  /// An item scanned at the place: one row of it per scan goes there — from the ramp first (two rows on the ramp =
  /// two scans), else from the only place it lies on. A tag row moves as the whole tag. Lying on several places, the
  /// storeman picks the piece by its tag or in Presun.
  Future<void> _item(String code, List<Map<String, dynamic>> items) async {
    final place = _place;
    final sku = '${items.first['sku']}';
    if (place == null) return fail(t('ts.place_first', {'code': sku}));
    final ids = [for (final i in items) i['item_id'] as int];
    var away = [
      for (final s in _free((await _get('/v1/work/putaway', {'item_id': ids}))['rows'] as List))
        if (s['place_id'] != place.id) s
    ];
    if (away.isEmpty) {
      // nothing left on the ramp: some of it here already = the second bucket of a row moved whole (Juraj 21.12.),
      // not a reason to take the item from another shelf
      final rows = [for (final id in ids) ..._free((await _get('/v1/stock', {'item_id': id, 'limit': 200}))['rows'] as List)];
      if (rows.isEmpty) return fail(t('ts.item_nowhere', {'sku': sku}));
      if (rows.any((s) => s['place_id'] == place.id)) return ok(t('ts.item_already', {'sku': sku, 'place': place.code}));
      away = rows;
    }
    final places = {for (final s in away) '${s['place_code']}'};
    if (places.length > 1) return fail(t('ts.item_places', {'sku': sku, 'places': places.take(5).join(', ')}));
    final s = away.first;
    if (s['location_kind'] == 'tag') {
      _pendingTag = {'code': s['location_code'], 'tag_sku': s['sku'], 'tag_item_name': s['item_name']};
      return _send(WorkStep('tag_move', {'tag_code': s['location_code'], 'to_location_id': place.id}));
    }
    _pendingTag = s;
    await _send(WorkStep('putaway', {'stock_id': s['stock_id'], 'qty': qtyText(s['free'] as num),
        'to_location_id': place.id, 'entry_method': 'scan'}));
  }

  /// Stock rows with something free to move, not packed in a parcel; 'free' = the quantity, 'place_id' = the place.
  static List<Map<String, dynamic>> _free(List rows) => [
        for (final s in rows.cast<Map<String, dynamic>>())
          if (s['parcel_id'] == null)
            if ((num.tryParse('${s['qty']}') ?? 0) - (num.tryParse('${s['allocated_qty'] ?? 0}') ?? 0) case final f when f > 0)
              {...s, 'free': f, 'place_id': s['place_id'] ?? s['location_id']}
      ];

  Future<void> _askNewGoods(String code) async {
    final yes = await askYesNo(t('recv.new_goods_q', {'code': code}), icon: Icons.add_a_photo_outlined,
        detail: t('ts.new_goods_detail'), yes: t('recv.new_goods_yes'), no: t('recv.new_goods_no'));
    if (yes != true || !mounted) return;
    final saved = await Navigator.push<Object>(
        context, stowRoute(context, (_) => NewGoodsScreen(barcode: code, place: _place)));
    if (saved is String && mounted) ok(saved);
  }

  Future<void> _return() async {
    final issued = _issued, place = _place;
    if (issued == null || place == null) return;
    final q = parseQty(_qty.text);
    if (q == null) return fail(t('pick.bad_qty'));
    final max = num.parse('${issued['qty']}');
    if (q > max) return fail(t('ts.ret_max', {'max': formatQty('${issued['qty']}'), 'uom': '${issued['uom'] ?? ''}'}));
    _pendingTag = {'code': issued['code'], 'tag_sku': issued['sku'], 'tag_item_name': issued['name']};
    await guard(() => _send(WorkStep('tag_return',
        {'tag_code': issued['code'], 'to_location_id': place.id, 'qty': qtyText(q)})));
  }

  Future<void> _send(WorkStep step) async {
    final r = await run(step);
    final loc = _pendingTag;
    if (r == null || loc == null || !mounted) return;
    _pendingTag = null;
    if (step.command == 'putaway') return _storedItem(loc, _codeOf(step), formatQty('${step.args['qty']}'));
    final back = step.command == 'tag_return';
    if (back) setState(() => _issued = null);
    _stored(loc, _codeOf(step), moved: back || r['moved'] != false, returned: back ? formatQty('${r['qty']}') : null);
  }

  String _codeOf(WorkStep step) => step.args['to_location_id'] == _place?.id ? _place!.code : '';

  String _withNote(String text) => _note == null ? text : '$_note · $text';

  void _stored(Map<String, dynamic> loc, String place, {required bool moved, String? returned}) {
    final tag = '${loc['code']}';
    setState(() {
      _done.removeWhere((d) => !d.item && d.tag == tag);
      _done.insert(0, (tag: tag, sku: '${loc['tag_sku'] ?? ''}', name: '${loc['tag_item_name'] ?? ''}',
          place: place, moved: moved, item: false));
    });
    final args = {'tag': tag, 'sku': '${loc['tag_sku'] ?? ''}', 'place': place, 'qty': returned ?? ''};
    ok(_withNote(t(returned != null ? 'ts.returned' : (moved ? 'ts.moved' : 'ts.already'), args)));
  }

  void _storedItem(Map<String, dynamic> s, String place, String qty) {
    final args = {'sku': '${s['sku']}', 'qty': qty, 'uom': '${s['uom'] ?? ''}', 'from': '${s['location_code']}',
        'place': place};
    setState(() => _done.insert(0, (tag: '$qty ${args['uom']} · ${args['from']}'.trim(), sku: args['sku']!,
        name: '${s['item_name'] ?? ''}', place: place, moved: true, item: true)));
    ok(_withNote(t('ts.item_moved', args)));
  }

  /// "2022-01-20" -> "20. 1. 2022".
  static String _day(Object? iso) {
    final d = DateTime.tryParse('$iso');
    return d == null ? '${iso ?? ''}' : '${d.day}. ${d.month}. ${d.year}';
  }

  Widget _issuedCard(Map<String, dynamic> i) {
    final muted = Theme.of(context).colorScheme.onSurfaceVariant;
    final to = '${i['issued_to'] ?? ''}'.trim();
    return TaskCard(key: const Key('ts.issued'), padding: const EdgeInsets.all(14), children: [
      Text('${i['code']}', style: monoStyle(context, 20)),
      Text('${i['sku']}', key: const Key('ts.issued.sku'), style: monoStyle(context, 22, context.stowColors.articleText)),
      if ('${i['name'] ?? ''}'.isNotEmpty) Text('${i['name']}', style: const TextStyle(fontSize: 16)),
      const SizedBox(height: 6),
      Text(t('ts.issued', {'date': _day(i['issued_on']), 'qty': formatQty('${i['qty']}'), 'uom': '${i['uom'] ?? ''}'}),
          key: const Key('ts.issued.when'), style: const TextStyle(fontSize: 16, fontWeight: FontWeight.w700)),
      if (to.isNotEmpty) Text(to, style: TextStyle(fontSize: 15, color: muted)),
      const SizedBox(height: 10),
      QtyField(controller: _qty, uom: '${i['uom'] ?? ''}', fieldKey: const Key('ts.qty'), small: true, min: 1,
          max: num.tryParse('${i['qty']}')),
    ]);
  }

  @override
  Future<void> retry() async {
    final step = pending;
    if (step != null) await guard(() => _send(step));
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final muted = theme.colorScheme.onSurfaceVariant;
    final place = _place;
    final here = [for (final d in _done) if (d.place == place?.code) d];
    return WorkScaffold(
      title: t('ts.title'),
      busy: busy,
      error: error,
      messages: messages(theme),
      strip: place == null
          ? null
          : InfoStrip(
              icon: Icons.shelves,
              iconColor: context.stowColors.locationText,
              child: Text(place.code, key: const Key('ts.place'),
                  style: monoStyle(context, 22, context.stowColors.locationText)),
            ),
      scanBar: place == null
          ? ScanBar(prompt: t('ts.scan_place'), kind: ScanKind.location)
          : ScanBar(prompt: t('ts.scan_tag', {'place': place.code}), kind: ScanKind.article, label: t('scan.l.any'),
              title: t('ts.l.tags'), hint: t('ts.hint_tag')),
      body: ListView(
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: [
          if (_issued != null) ...[_issuedCard(_issued!), const SizedBox(height: 12)],
          if (place == null) EmptyState(icon: Icons.shelves, title: t('ts.intro')),
          if (place != null) ListHeader(t('ts.here', {'place': place.code, 'n': '${here.length}'})),
          for (final (i, d) in here.indexed)
            ListCard(
              key: Key(d.item ? 'ts.item.${d.sku}.${here.length - i}' : 'ts.tag.${d.tag}'),
              trailing: Icon(d.moved ? Icons.check_circle : Icons.check_circle_outline,
                  color: d.moved ? context.stowColors.done : muted),
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(d.sku, style: monoStyle(context, 18, context.stowColors.articleText)),
                if (d.name.isNotEmpty)
                  Text(d.name, maxLines: 1, overflow: TextOverflow.ellipsis, style: const TextStyle(fontSize: 16)),
                Text(d.moved ? d.tag : '${d.tag} · ${t('ts.was_here')}', style: TextStyle(fontSize: 14, color: muted)),
              ]),
            ),
        ],
      ),
      secondary: [
        if (_issued != null)
          OutlinedButton.icon(
            key: const Key('ts.not_return'),
            onPressed: blocked ? null : () => setState(() { _issued = null; info = null; }),
            icon: const Icon(Icons.close),
            label: Text(t('ts.not_return')),
          ),
      ],
      primary: _issued != null
          ? FilledButton.icon(
              key: const Key('ts.return'),
              onPressed: blocked ? null : _return,
              icon: const Icon(Icons.assignment_return),
              label: Text(t('ts.return').toUpperCase()),
            )
          : null,
    );
  }
}
