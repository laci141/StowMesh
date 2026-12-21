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

typedef StoredTag = ({String tag, String sku, String name, String place, bool moved});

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

  /// Neither a place nor a tag (Dielňa 21.12.: a carton's own code, an EAN): an item is moved in the putaway screen;
  /// a code the warehouse does not know is offered as new goods on this place.
  Future<void> _notTag(String code) async {
    if (isWebLink(code)) return fail(t('scan.web_link'));
    final r = await _get('/v1/items', {'code': code});
    final item = (r['rows'] as List).cast<Map<String, dynamic>>().firstOrNull;
    if (item != null) return fail(t('ts.item', {'code': code, 'sku': '${item['sku']}', 'menu': t('menu.putaway')}));
    if (!mounted) return;
    if (!App.of(context).session.can('capture_new_goods')) return fail(t('ts.unknown', {'code': code}));
    unawaited(_askNewGoods(code)); // asked after the scan step, not under its busy bar
  }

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
    final back = step.command == 'tag_return';
    if (back) setState(() => _issued = null);
    _stored(loc, _codeOf(step), moved: back || r['moved'] != false, returned: back ? formatQty('${r['qty']}') : null);
  }

  String _codeOf(WorkStep step) => step.args['to_location_id'] == _place?.id ? _place!.code : '';

  String _withNote(String text) => _note == null ? text : '$_note · $text';

  void _stored(Map<String, dynamic> loc, String place, {required bool moved, String? returned}) {
    final tag = '${loc['code']}';
    setState(() {
      _done.removeWhere((d) => d.tag == tag);
      _done.insert(0, (tag: tag, sku: '${loc['tag_sku'] ?? ''}', name: '${loc['tag_item_name'] ?? ''}',
          place: place, moved: moved));
    });
    final args = {'tag': tag, 'sku': '${loc['tag_sku'] ?? ''}', 'place': place, 'qty': returned ?? ''};
    ok(_withNote(t(returned != null ? 'ts.returned' : (moved ? 'ts.moved' : 'ts.already'), args)));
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
          for (final d in here)
            ListCard(
              key: Key('ts.tag.${d.tag}'),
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
