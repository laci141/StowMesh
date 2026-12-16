import 'package:flutter/material.dart';

import '../app_scope.dart';
import '../scan.dart';
import '../steps.dart';
import '../theme/stow_theme.dart';
import '../widgets/scan_bar.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';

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
  final List<StoredTag> _done = [];

  Future<Map<String, dynamic>> _get(String path, Map<String, Object?> query) =>
      withSession(context, (s) => s.api!.get(path, token: s.token, query: query));

  @override
  void onScan(Scan scan) {
    if (blocked) return;
    guard(() => _scan(scan.code.trim().toUpperCase()));
  }

  Future<void> _scan(String code) async {
    final r = await _get('/v1/locations', {'code': code});
    final loc = (r['rows'] as List).cast<Map<String, dynamic>>().firstOrNull;
    if (loc == null) return fail(isWebLink(code) ? t('scan.web_link') : t('ts.unknown', {'code': code}));
    if (loc['kind'] != 'tag') {
      setState(() => _place = (id: loc['location_id'] as int, code: code));
      return ok();
    }
    final place = _place;
    if (place == null) return fail(t('ts.place_first', {'code': code}));
    if (loc['parent_id'] == place.id) return _stored(loc, place.code, moved: false);
    _pendingTag = loc;
    await _send(WorkStep('tag_move', {'tag_code': code, 'to_location_id': place.id}));
  }

  Future<void> _send(WorkStep step) async {
    final r = await run(step);
    final loc = _pendingTag;
    if (r == null || loc == null || !mounted) return;
    _pendingTag = null;
    _stored(loc, _codeOf(step), moved: r['moved'] != false);
  }

  String _codeOf(WorkStep step) => step.args['to_location_id'] == _place?.id ? _place!.code : '';

  void _stored(Map<String, dynamic> loc, String place, {required bool moved}) {
    final tag = '${loc['code']}';
    setState(() {
      _done.removeWhere((d) => d.tag == tag);
      _done.insert(0, (tag: tag, sku: '${loc['tag_sku'] ?? ''}', name: '${loc['tag_item_name'] ?? ''}',
          place: place, moved: moved));
    });
    ok(t(moved ? 'ts.moved' : 'ts.already', {'tag': tag, 'sku': '${loc['tag_sku'] ?? ''}', 'place': place}));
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
    );
  }
}
