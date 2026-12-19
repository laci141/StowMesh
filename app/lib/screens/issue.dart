import 'package:flutter/material.dart';

import '../app_scope.dart';
import '../scan.dart';
import '../steps.dart';
import '../theme/stow_theme.dart';
import '../widgets/scan_bar.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';

enum IssueStage { place, item, qty }

typedef IssueLine = ({int locationId, String place, int itemId, String sku, String uom, String qty});

/// Issue without a document from the ERP: the reason, then place – item – count for every line, for whom, and one
/// step that issues all lines or none. Only free stock; the reason goes to the ERP with the issue.
class IssueScreen extends StatefulWidget {
  const IssueScreen({super.key});

  @override
  State<IssueScreen> createState() => _IssueScreenState();
}

class _IssueScreenState extends State<IssueScreen> with ScanListener, WorkSteps {
  List<Map<String, dynamic>>? _reasons;
  String? _reason;
  List<Map<String, dynamic>> _projects = const [];
  String? _project;
  IssueStage _stage = IssueStage.place;
  ({int id, String code, int warehouseId})? _place;
  Map<String, dynamic>? _item;
  final List<IssueLine> _lines = [];
  final _qty = TextEditingController();
  final _recipient = TextEditingController();

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_reasons == null && !busy) _load();
  }

  @override
  void dispose() {
    _qty.dispose();
    _recipient.dispose();
    super.dispose();
  }

  Future<Map<String, dynamic>> _get(String path, [Map<String, Object?> query = const {}]) =>
      withSession(context, (s) => s.api!.get(path, token: s.token, query: query));

  Future<void> _load() async {
    busy = true; // no setState: called from didChangeDependencies
    try {
      final r = await _get('/v1/issue-reasons');
      final p = await _get('/v1/projects');
      if (!mounted) return;
      setState(() {
        _reasons = (r['rows'] as List).cast<Map<String, dynamic>>();
        _projects = (p['rows'] as List).cast<Map<String, dynamic>>();
      });
    } catch (e) {
      fail(e);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  /// The reasons did not come (lost answer): without them nothing can be issued, so "Retry" loads them again.
  @override
  bool get canReload => _reasons == null && !busy;

  @override
  Future<void> retry() async {
    final step = pending;
    if (step != null) return _send(step);
    if (_reasons == null) {
      await _load();
      if (_reasons != null && mounted) setState(() => error = null);
    }
  }

  @override
  void onScan(Scan scan) {
    if (blocked) return;
    // the work goes on from the scan: the keypad types the count again, not the recipient typed before
    FocusManager.instance.primaryFocus?.unfocus();
    final code = scan.code.trim();
    switch (_stage) {
      case IssueStage.place:
        guard(() => _scanPlace(code.toUpperCase()));
      case IssueStage.item:
      case IssueStage.qty:
        guard(() => tagRe.hasMatch(code.toUpperCase()) ? _scanPlace(code.toUpperCase()) : _scanItem(code));
    }
  }

  /// Keypad: the quantity and Enter = add the line (review v16 A2).
  @override
  void onKey(PadKey key) {
    if (blocked || _stage != IssueStage.qty || _item == null) return;
    qtyKey(key, _qty, () async => _add());
  }

  Future<void> _scanPlace(String code) async {
    final r = await _get('/v1/locations', {'code': code});
    final loc = (r['rows'] as List).cast<Map<String, dynamic>>().firstOrNull;
    if (loc == null) return fail(t('pick.unknown_place', {'code': code}));
    final tag = loc['kind'] == 'tag';
    suggestQty(_qty, tag ? '1' : '');
    setState(() {
      _place = (id: loc['location_id'] as int, code: code, warehouseId: loc['warehouse_id'] as int? ?? 1);
      // a tag names the exact piece: its item is known, only the count is left
      _item = tag
          ? {'item_id': loc['tag_item_id'], 'sku': loc['tag_sku'], 'name': loc['tag_item_name'], 'uom': loc['tag_uom']}
          : null;
      _stage = tag ? IssueStage.qty : IssueStage.item;
    });
    ok();
  }

  Future<void> _scanItem(String code) async {
    final r = await _get('/v1/items', {'code': code});
    final item = (r['rows'] as List).cast<Map<String, dynamic>>().firstOrNull;
    if (item == null) return fail(isWebLink(code) ? t('scan.web_link') : t('ret.unknown_item', {'code': code}));
    _qty.clear();
    setState(() {
      _item = item;
      _stage = IssueStage.qty;
    });
    ok();
  }

  void _add() {
    final q = parseQty(_qty.text);
    if (q == null) return fail(t('pick.bad_qty'));
    final item = _item!;
    setState(() {
      _lines.add((
        locationId: _place!.id, place: _place!.code, itemId: item['item_id'] as int, sku: '${item['sku']}',
        uom: '${item['uom'] ?? ''}', qty: formatQty(q.toString()),
      ));
      _item = null;
      // the next item is usually from the same place; after a tag, the next piece has its own tag
      _stage = tagRe.hasMatch(_place!.code) ? IssueStage.place : IssueStage.item;
    });
    ok();
  }

  String get _reasonName => '${_reasons?.where((r) => r['code'] == _reason).firstOrNull?['name'] ?? _reason}';

  bool get _projectRequired => _reasons?.where((r) => r['code'] == _reason).firstOrNull?['project_required'] == true;

  Future<void> _issue() async {
    if (_reason == null) return fail(t('iss.pick_reason'));
    if (_project == null && _projectRequired) return fail(t('iss.pick_project'));
    final reason = _project == null ? _reasonName : '$_reasonName · $_project';
    final yes = await askYesNo(t('iss.send_q', {'n': t.n('iss.lines', _lines.length), 'reason': reason}));
    if (yes != true || !mounted) return;
    final recipient = _recipient.text.trim();
    await _send(WorkStep('issue_stock', {
      'warehouse_id': _place!.warehouseId,
      'reason': _reason,
      if (_project != null) 'project': _project,
      'issue_lines': [for (final l in _lines) {'location_id': l.locationId, 'item_id': l.itemId, 'qty': l.qty}],
      if (recipient.isNotEmpty) 'recipient': recipient,
    }));
  }

  Future<void> _send(WorkStep step) async {
    Map<String, dynamic>? r;
    await guard(() async => r = await run(step));
    if (r == null || !mounted) return;
    setState(() {
      _lines.clear();
      _recipient.clear();
      _reason = null;
      _project = null;
      _place = null;
      _stage = IssueStage.place;
    });
    ok(t('iss.done', {'no': r!['issue_no']}));
  }

  /// Back / system Back with collected lines: they are only on the reader, so they are dropped on purpose or kept
  /// (systematic flow test: system Back dropped them without a word).
  Future<void> _leave() async {
    if (_lines.isNotEmpty) {
      final args = {'n': t.n('iss.lines', _lines.length)};
      final drop = await askYesNo(t('iss.leave_q', args),
          icon: Icons.delete_outline, careful: true, detail: t('iss.leave_detail'), yes: t('iss.leave_yes'), no: t('iss.leave_no'));
      if (drop != true || !mounted) return;
      setState(_lines.clear);
    }
    if (mounted) Navigator.pop(context);
  }

  ScanBar _scanBar() => switch (_stage) {
        IssueStage.place => ScanBar(prompt: t('iss.scan_place'), kind: ScanKind.location),
        IssueStage.item => ScanBar(prompt: t('iss.scan_item'), kind: ScanKind.article),
        IssueStage.qty => ScanBar(prompt: t('iss.qty'), kind: ScanKind.count, label: t('scan.l.count'), title: t('iss.qty')),
      };

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final cs = theme.colorScheme;
    final muted = cs.onSurfaceVariant;
    final reasons = _reasons;
    final item = _item;
    return PopScope(
      canPop: _lines.isEmpty,
      onPopInvokedWithResult: (didPop, _) {
        if (!didPop && !blocked) _leave();
      },
      child: WorkScaffold(
      title: t('iss.title'),
      busy: busy,
      error: error,
      messages: messages(theme),
      strip: _place != null && _stage != IssueStage.place
          ? InfoStrip(
              icon: Icons.shelves,
              iconColor: context.stowColors.locationText,
              actions: [
                OutlinedButton(
                  key: const Key('iss.other_place'),
                  style: stripButton,
                  onPressed: blocked ? null : () => setState(() => _stage = IssueStage.place),
                  child: Text(t('iss.other_place')),
                ),
              ],
              child: Text(_place!.code, key: const Key('iss.place'), style: monoStyle(context, 20, context.stowColors.locationText)),
            )
          : null,
      scanBar: _scanBar(),
      body: ListView(
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: [
          if (item != null && _stage == IssueStage.qty)
            TaskCard(padding: const EdgeInsets.all(14), children: [
              Text('${item['sku']}', key: const Key('iss.sku'), style: monoStyle(context, 22, context.stowColors.articleText)),
              Text('${item['name'] ?? ''}', style: const TextStyle(fontSize: 16)),
              const SizedBox(height: 10),
              QtyField(controller: _qty, uom: '${item['uom'] ?? ''}', fieldKey: const Key('iss.qty'), small: true),
            ]),
          if (reasons != null && reasons.isEmpty)
            Text(t('iss.no_reasons'), key: const Key('iss.no_reasons'),
                style: TextStyle(fontSize: 17, fontWeight: FontWeight.w700, color: context.stowColors.error)),
          if (reasons != null && reasons.isNotEmpty) ...[
            const SizedBox(height: 8),
            FieldLabel(t('iss.reason')),
            const SizedBox(height: 6),
            Wrap(spacing: 8, runSpacing: 8, children: [
              for (final r in reasons)
                ChoiceChip(
                  key: Key('iss.reason.${r['code']}'),
                  label: Text('${r['name']}', style: const TextStyle(fontSize: 16)),
                  selected: _reason == r['code'],
                  onSelected: blocked ? null : (_) => setState(() => _reason = r['code'] as String),
                ),
            ]),
          ],
          if (_projects.isNotEmpty) ...[
            const SizedBox(height: 12),
            InputDecorator(
              decoration: InputDecoration(labelText: t('iss.project')),
              child: DropdownButtonHideUnderline(
                child: DropdownButton<String?>(
                  key: const Key('iss.project'),
                  value: _project,
                  isExpanded: true,
                  isDense: true,
                  onChanged: blocked ? null : (v) => setState(() => _project = v),
                  items: [
                    DropdownMenuItem(value: null, child: Text(t('iss.no_project'))),
                    for (final p in _projects)
                      DropdownMenuItem(
                        key: Key('iss.project.${p['code']}'),
                        value: '${p['code']}',
                        child: Text('${p['code']} · ${p['name']}', overflow: TextOverflow.ellipsis),
                      ),
                  ],
                ),
              ),
            ),
          ],
          const SizedBox(height: 12),
          if (_lines.isNotEmpty) ListHeader(t.n('iss.lines', _lines.length)),
          for (final (i, l) in _lines.indexed)
            ListCard(
              key: Key('iss.line.$i'),
              trailing: Row(mainAxisSize: MainAxisSize.min, children: [
                CountOf(value: l.qty, label: l.uom),
                IconButton(
                  key: Key('iss.remove.$i'),
                  tooltip: t('iss.remove'),
                  onPressed: blocked ? null : () => setState(() => _lines.removeAt(i)),
                  icon: const Icon(Icons.delete_outline),
                ),
              ]),
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(l.sku, style: monoStyle(context, 18, context.stowColors.articleText)),
                Text(l.place, style: TextStyle(fontSize: 15, color: muted)),
              ]),
            ),
          if (_lines.isNotEmpty)
            ScanThrough( // a scan still reaches the screen while the field has focus
              controller: _recipient,
              child: TextField(
                key: const Key('iss.recipient'),
                controller: _recipient,
                decoration: InputDecoration(labelText: t('iss.recipient')),
              ),
            ),
        ],
      ),
      primary: _stage == IssueStage.qty
          ? FilledButton.icon(
              key: const Key('iss.add'),
              onPressed: blocked ? null : _add,
              icon: const Icon(Icons.add),
              label: Text(t('iss.add').toUpperCase()),
            )
          : (_lines.isNotEmpty
              ? FilledButton.icon(
                  key: const Key('iss.send'),
                  onPressed: blocked ? null : _issue,
                  icon: const Icon(Icons.outbox),
                  label: Text('${t('iss.send').toUpperCase()} · ${t.n('iss.lines', _lines.length)}',
                      overflow: TextOverflow.ellipsis),
                )
              : null),
      ),
    );
  }
}
