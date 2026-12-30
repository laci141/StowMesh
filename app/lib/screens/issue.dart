import 'dart:async';

import 'package:flutter/material.dart';

import '../app_scope.dart';
import '../scan.dart';
import '../steps.dart';
import '../theme/stow_theme.dart';
import '../widgets/line_draft.dart';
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

class _IssueScreenState extends State<IssueScreen> with ScanListener, WorkSteps, LineDraft {
  List<Map<String, dynamic>>? _reasons;
  String? _reason;
  List<Map<String, dynamic>> _projects = const [];
  String? _project;
  IssueStage _stage = IssueStage.place;
  ({int id, String code, int warehouseId, bool tag})? _place;
  Map<String, dynamic>? _item;
  List<Map<String, dynamic>> _where = const []; // places of the item scanned instead of a place (21.12.)

  /// One step takes the first [maxStepLines]; a line over the limit waits behind them in the same list, so the person sees
  /// it, and starts the next one (AI review v19 V12, capability review 492).
  final List<IssueLine> _lines = [];
  String? _stepId; // the step the first lines are being sent in: once it is kept, the draft keeps only those behind them

  /// Why the last send of these lines was held back (an older step may be this work, capability review 444): the lines
  /// stay, so the next send asks with these words, never with the usual question alone.
  String? _held;
  List<IssueLine> get _inStep => _lines.take(maxStepLines).toList();
  bool get _typed => _item != null && _qty.text.trim().isNotEmpty;
  final _qty = TextEditingController();
  final _recipient = TextEditingController();

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_reasons == null && !busy) _load();
  }

  @override
  void initState() {
    super.initState();
    _recipient.addListener(_recipientChanged);
  }

  String _kept = '';

  void _recipientChanged() {
    if (_recipient.text == _kept) return;
    _kept = _recipient.text;
    if (_lines.isNotEmpty) keepDraft();
  }

  @override
  String get draftName => 'issue';

  static Map<String, Object?> _lineJson(IssueLine l) => {
        'location_id': l.locationId,
        'place': l.place,
        'item_id': l.itemId,
        'sku': l.sku,
        'uom': l.uom,
        'qty': l.qty,
      };

  static IssueLine _lineOf(Map<String, dynamic> l) => (
        locationId: l['location_id'] as int, place: '${l['place']}', itemId: l['item_id'] as int, sku: '${l['sku']}',
        uom: '${l['uom'] ?? ''}', qty: '${l['qty']}',
      );

  @override
  Map<String, Object?>? draftNow() => _lines.isEmpty
      ? null
      : {
          'place': _place == null ? null : {
                  'id': _place!.id,
                  'code': _place!.code,
                  'warehouse_id': _place!.warehouseId,
                  'tag': _place!.tag,
                },
          'lines': [for (final l in _lines) _lineJson(l)],
          if (_stepId case final id?) ...{'step': id, 'sent': _inStep.length},
          'reason': _reason,
          'project': _project,
          'recipient': _recipient.text,
          'held': ?_held,
        };

  @override
  void restoreDraft(Map<String, dynamic> d) {
    final p = d['place'];
    _place = p is Map
        ? (
            id: p['id'] as int,
            code: '${p['code']}',
            warehouseId: p['warehouse_id'] as int? ?? 1,
            tag: p['tag'] as bool? ?? tagRe.hasMatch('${p['code']}'), // a draft kept before the kind was kept
          )
        : null;
    _lines
      ..clear()
      ..addAll((d['lines'] as List).cast<Map<String, dynamic>>().map(_lineOf));
    // a reason or project the server no longer offers is not restored
    _reason = _reasons?.any((r) => r['code'] == d['reason']) == true ? d['reason'] as String : null;
    _project = _projects.any((p) => p['code'] == d['project']) ? d['project'] as String : null;
    _recipient.text = '${d['recipient'] ?? ''}';
    _held = d['held'] as String?;
    _stepId = null;
    _item = null;
    _stage = _place == null || _place!.tag ? IssueStage.place : IssueStage.item;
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
      // kept lines come back with their reason and project, so only once these are known
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) offerDraft();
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
        guard(() => _scanPlace(code));
      case IssueStage.item:
      case IssueStage.qty:
        guard(() => _scanItem(code));
    }
  }

  /// Keypad: the quantity and Enter = add the line (review v16 A2).
  @override
  void onKey(PadKey key) {
    if (blocked || _stage != IssueStage.qty || _item == null) return;
    qtyKey(key, _qty, () async => _add());
  }

  /// A place or a tag; the item itself also works (the person does not know the place or it has no label, Dielňa
  /// 21.12.): the app then finds where the item lies.
  Future<void> _scanPlace(String code) async {
    final s = await scanHere(_get, code, context: 'place');
    if (s.isPlace) {
      _takePlace(s.location!, s.code);
      return ok();
    }
    if (s.kind == 'item') return _itemFirst(s.items.first);
    if (s.isTag) return fail(t('pick.unknown_place', {'code': s.code}));
    fail(isWebLink(code) ? t('scan.web_link') : t('iss.unknown_code', {'code': code}));
  }

  void _takePlace(Map<String, dynamic> loc, String code, [Map<String, dynamic>? item]) {
    final tag = loc['kind'] == 'tag';
    suggestQty(_qty, tag ? '1' : '');
    setState(() {
      _where = const [];
      _place = (id: loc['location_id'] as int, code: code, warehouseId: loc['warehouse_id'] as int? ?? 1, tag: tag);
      // a tag names the exact piece: its item is known, only the count is left
      _item = item ??
          (tag
              ? {'item_id': loc['tag_item_id'], 'sku': loc['tag_sku'], 'name': loc['tag_item_name'], 'uom': loc['tag_uom']}
              : null);
      _stage = _item != null ? IssueStage.qty : IssueStage.item;
    });
  }

  /// The item scanned first: one place with its free stock = that place; more = the person taps the one in hand.
  Future<void> _itemFirst(Map<String, dynamic> item) async {
    final s = await _get('/v1/stock', {'item_id': item['item_id'], 'limit': 200});
    final free = <int, Map<String, dynamic>>{};
    for (final row in (s['rows'] as List).cast<Map<String, dynamic>>()) {
      final q = (num.tryParse('${row['qty']}') ?? 0) - (num.tryParse('${row['allocated_qty']}') ?? 0);
      if (row['hold_code'] != null || q <= 0 || !_issuable.contains(row['location_kind'])) continue;
      final id = row['location_id'] as int;
      final had = free[id];
      free[id] = {...row, 'free': (had == null ? 0 : had['free'] as num) + q};
    }
    final places = free.values.toList()..sort((a, b) => '${a['location_code']}'.compareTo('${b['location_code']}'));
    if (places.isEmpty) return fail(t('iss.nowhere', {'sku': item['sku']}));
    // review v19 S5: one place on the first page of 200 rows is not the only place when more rows follow
    if (places.length == 1 && s['next_after_id'] == null) {
      _pickWhere(places.single, item);
      return ok(t('iss.found', {'sku': item['sku'], 'place': _whereName(places.single)}));
    }
    setState(() {
      _where = places;
      _item = item;
    });
    warn(t('iss.where', {'sku': item['sku'], 'n': '${places.length}'}));
  }

  static const _issuable = {'storage', 'pick', 'quarantine', 'receiving', 'tag'};

  String _whereName(Map<String, dynamic> w) => w['location_kind'] == 'tag' && w['place_code'] != w['location_code']
      ? '${w['location_code']} · ${w['place_code']}'
      : '${w['location_code']}';

  void _pickWhere(Map<String, dynamic> w, Map<String, dynamic> item) {
    _takePlace({'location_id': w['location_id'], 'kind': w['location_kind'], 'warehouse_id': w['warehouse_id']},
        '${w['location_code']}', item);
  }

  Future<void> _scanItem(String code) async {
    final s = await scanHere(_get, code, context: 'item');
    final item = s.kind == 'item' ? s.items.first : null;
    if (item == null) {
      // a tag (also a sticker of another system, Dielňa KOD 12036U3I, 21.12.) or a place: the place names the goods
      if (s.isPlace) {
        _takePlace(s.location!, s.code);
        return ok();
      }
      if (s.isTag) return fail(t('pick.unknown_place', {'code': s.code}));
      return fail(isWebLink(code) ? t('scan.web_link') : t('ret.unknown_item', {'code': code}));
    }
    if (_typed) return unawaited(_switchItem(item));
    _setItem(item);
  }

  /// AI review v19 S6: the next item while a count is typed asks first — add the started line, or drop it on purpose.
  /// ESC leaves the started line as it is.
  Future<void> _switchItem(Map<String, dynamic> next) async {
    final qty = _qty.text.trim();
    final add = await askYesNo(
      t('lines.unfinished_q', {'sku': '${_item!['sku']}', 'qty': qty}),
      escapeNo: false,
      yes: t('lines.unfinished_add', {'qty': qty}),
      no: t('lines.unfinished_drop'),
    );
    if (add == null || !mounted) return;
    if (add) {
      await _add();
      // not added (a bad count, a full list): the started line stays; after a tag the next piece needs its own tag
      if (_item != null || !mounted || _stage == IssueStage.place || _lines.length > maxStepLines) return;
    }
    _setItem(next);
  }

  void _setItem(Map<String, dynamic> item) {
    _qty.clear();
    setState(() {
      _item = item;
      _stage = IssueStage.qty;
    });
    ok();
  }

  Future<void> _add() async {
    final q = parseQty(_qty.text);
    if (q == null) return fail(t('pick.bad_qty'));
    final item = _item!;
    final IssueLine line = (
      locationId: _place!.id, place: _place!.code, itemId: item['item_id'] as int, sku: '${item['sku']}',
      uom: '${item['uom'] ?? ''}', qty: qtyText(q),
    );
    // one step takes at most 100 lines: the person may issue these first, this line then starts the next list
    // (review v17 S4, v18 M3)
    if (_lines.length >= maxStepLines) {
      final send = await askYesNo(t('lines.full_q', {'max': '$maxStepLines'}),
          detail: t('lines.full_detail'), yes: t('lines.full_send'), no: t('lines.full_wait'));
      if (send == true && mounted) await _issue(ask: false, over: line);
      return;
    }
    setState(() {
      _lines.add(line);
      _item = null;
      // the next item is usually from the same place; after a tag, the next piece has its own tag
      _stage = _place!.tag ? IssueStage.place : IssueStage.item;
    });
    keepDraft();
    ok();
  }

  String get _reasonName => '${_reasons?.where((r) => r['code'] == _reason).firstOrNull?['name'] ?? _reason}';

  bool get _projectRequired => _reasons?.where((r) => r['code'] == _reason).firstOrNull?['project_required'] == true;

  Future<void> _issue({bool ask = true, IssueLine? over}) async {
    if (_reason == null) return fail(t('iss.pick_reason'));
    if (_project == null && _projectRequired) return fail(t('iss.pick_project'));
    final reason = _project == null ? _reasonName : '$_reasonName · $_project';
    if (ask || _held != null) {
      final yes = await askYesNo(t('iss.send_q', {'n': t.n('iss.lines', _inStep.length), 'reason': reason}),
          careful: _held != null, detail: _held);
      if (yes != true || !mounted) return;
    }
    final recipient = _recipient.text.trim();
    await _send(WorkStep('issue_stock', {
      'warehouse_id': _place!.warehouseId,
      'reason': _reason,
      if (_project != null) 'project': _project,
      'issue_lines': [for (final l in _inStep) {'location_id': l.locationId, 'item_id': l.itemId, 'qty': l.qty}],
      if (recipient.isNotEmpty) 'recipient': recipient,
    }), over: over);
  }

  /// [over]: the line that did not fit into the issued ones — after the answer it is the first line of the next list,
  /// with the same reason, project and recipient.
  Future<void> _send(WorkStep step, {IssueLine? over}) async {
    Map<String, dynamic>? r;
    final sent = _inStep;
    if (over != null) {
      setState(() {
        _lines.add(over);
        _item = null;
        _stage = _place!.tag ? IssueStage.place : IssueStage.item;
      });
    }
    _stepId = step.id;
    keepDraft();
    final label = linesLabel(t, [for (final l in sent) (qty: l.qty, uom: l.uom, sku: l.sku, place: l.place)]);
    await guard(() async => r = await run(step, label: label, of: 'issue:${step.id}'));
    if (!mounted) return;
    if (r == null) {
      if (pending == null) {
        _stepId = null;
        _held = heldBack ?? _held;
        keepDraft(); // refused: the lines are still only on the reader
      }
      return;
    }
    _stepId = null;
    _held = null;
    setState(() {
      _lines.removeRange(0, sent.length);
      _item = null;
      if (_lines.isNotEmpty) {
        _stage = _place!.tag ? IssueStage.place : IssueStage.item;
      } else {
        _recipient.clear();
        _reason = null;
        _project = null;
        _place = null;
        _stage = IssueStage.place;
      }
    });
    final next = _lines.firstOrNull;
    if (next != null) keepDraft();
    ok([t('iss.done', {'no': r!['issue_no']}), if (next != null) t('lines.next_kept', {'sku': next.sku})].join(' '));
  }

  /// Back / system Back with collected lines: they are only on the reader, so they are dropped on purpose or kept
  /// (systematic flow test: system Back dropped them without a word).
  /// The started line counts too (AI review v19 S6): an item with a typed count, not yet added.
  Future<void> _leave() async {
    final open = _lines.length + (_typed ? 1 : 0);
    if (open > 0) {
      final args = {'n': t.n('iss.lines', open)};
      final drop = await askYesNo(
        t('iss.leave_q', args),
        icon: Icons.delete_outline,
        careful: true,
        detail: t('iss.leave_detail'),
        yes: t('iss.leave_yes'),
        no: t('iss.leave_no'),
      );
      if (drop != true || !mounted) return;
      setState(() {
        _lines.clear();
        _item = null;
      });
      dropDraft();
    }
    if (mounted) Navigator.pop(context);
  }

  ScanBar _scanBar() => switch (_stage) {
        IssueStage.place =>
          ScanBar(prompt: t('iss.scan_place'), kind: ScanKind.location, hint: t('iss.hint_place')),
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
      canPop: _lines.isEmpty && _item == null,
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
          if (_where.isNotEmpty && _stage == IssueStage.place && item != null) ...[
            ListHeader(t('iss.where_title', {'sku': '${item['sku']}'})),
            for (final w in _where)
              ListCard(
                key: Key('iss.where.${w['location_code']}'),
                onTap: blocked
                    ? null
                    : () {
                        _pickWhere(w, item);
                        ok();
                      },
                trailing: CountOf(value: formatQty('${w['free']}'), label: '${w['uom'] ?? ''}'),
                child: Text(_whereName(w), style: monoStyle(context, 20, context.stowColors.locationText)),
              ),
            const SizedBox(height: 12),
          ],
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
                  onSelected: blocked
                      ? null
                      : (_) {
                          setState(() => _reason = r['code'] as String);
                          if (_lines.isNotEmpty) keepDraft();
                        },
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
                  onChanged: blocked
                      ? null
                      : (v) {
                          setState(() => _project = v);
                          if (_lines.isNotEmpty) keepDraft();
                        },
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
          if (_lines.isNotEmpty) ListHeader(linesOfMax(t, _lines.length)),
          for (final (i, l) in _lines.indexed)
            ListCard(
              key: Key('iss.line.$i'),
              trailing: Row(mainAxisSize: MainAxisSize.min, children: [
                CountOf(value: l.qty, label: l.uom),
                IconButton(
                  key: Key('iss.remove.$i'),
                  tooltip: t('iss.remove'),
                  onPressed: blocked
                      ? null
                      : () {
                          setState(() => _lines.removeAt(i));
                          if (_lines.isEmpty) _held = null;
                          keepDraft();
                        },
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
                  label: Text('${t('iss.send').toUpperCase()} · ${t.n('iss.lines', _inStep.length)}',
                      overflow: TextOverflow.ellipsis),
                )
              : null),
      ),
    );
  }
}
