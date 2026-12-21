import 'package:flutter/material.dart';

import '../app_scope.dart';
import '../code_kind.dart';
import '../scan.dart';
import '../sound.dart';
import '../steps.dart';
import '../theme/stow_theme.dart';
import '../widgets/scan_bar.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';

/// One kind of goods scanned into the check.
class _Line {
  _Line(this.itemId, this.sku, this.name, this.uom);

  final int itemId;
  final String sku;
  final String name;
  final String uom;
  int qty = 0;
}

/// Parcel check (V-C1, 18.12.): the picker scans the label of his parcel and then its goods blind — only the
/// kinds of goods (each once) or with pieces — and the server says what is missing, what is extra and where the
/// count differs. The office can give a check to a person (the list on top). Nothing in the stock changes.
class ParcelCheckScreen extends StatefulWidget {
  const ParcelCheckScreen({super.key, this.sscc});

  final String? sscc; // opened from My history on this parcel: its check starts at once (own check, items only)

  @override
  State<ParcelCheckScreen> createState() => _ParcelCheckScreenState();
}

class _ParcelCheckScreenState extends State<ParcelCheckScreen> with ScanListener, WorkSteps {
  List<Map<String, dynamic>>? _checks; // given by the office to me or to anybody
  int? _parcelId;
  String? _sscc;
  int? _checkId;
  String _mode = 'items';
  final _lines = <int, _Line>{};
  final _order = <int>[]; // the last scanned first
  final _unknown = <String>[];
  final _items = <String, Map<String, dynamic>?>{}; // code -> item (null = no item)
  Map<String, dynamic>? _result;
  bool _opened = false; // the parcel from My history taken once (a refresh later does not start it again)

  Future<Map<String, dynamic>> _get(String path, [Map<String, Object?>? query]) =>
      withSession(context, (s) => s.api!.get(path, token: s.token, query: query));

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_checks == null && !busy) _load();
  }

  Future<void> _load() async {
    busy = true; // no setState: also called from didChangeDependencies
    try {
      final r = await _get('/v1/work/parcel-checks');
      if (!mounted) return;
      setState(() => _checks = (r['rows'] as List).cast<Map<String, dynamic>>());
      final start = widget.sscc;
      if (start != null && !_opened) {
        _opened = true;
        await _scanParcel(start);
      }
    } catch (e) {
      fail(e);
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Future<void> retry() async {
    final step = pending;
    if (step != null) await guard(() => _send(step));
  }

  static String _end(String sscc) => sscc.length > 4 ? '…${sscc.substring(sscc.length - 4)}' : sscc;

  @override
  void onScan(Scan scan) {
    if (blocked) return busyInput('scan', scan.code);
    final code = scan.code.trim();
    if (_result != null) {
      if (ssccOf(code) == null) return fail(t('pcheck.done_first'));
      guard(() async {
        await _next();
        await _scanParcel(code);
      });
    } else if (_parcelId == null) {
      guard(() => _scanParcel(code));
    } else {
      guard(() => _scanItem(code));
    }
  }

  Future<void> _scanParcel(String label) async {
    final sscc = ssccOf(label);
    if (sscc == null) return fail(t('pick.not_sscc', {'code': label}));
    final given = (_checks ?? const []).where((k) => k['sscc'] == sscc).firstOrNull;
    if (given != null) return _start(given);
    final p = await _get('/v1/parcels/$sscc');
    if (p['status'] == 'shipped' || p['status'] == 'cancelled') {
      return fail(t('pcheck.not_here', {'sscc': _end(sscc)}));
    }
    _begin(p['parcel_id'] as int, sscc, null, _mode);
  }

  void _start(Map<String, dynamic> k) =>
      _begin(k['parcel_id'] as int, '${k['sscc']}', k['check_id'] as int, '${k['mode']}');

  void _begin(int parcelId, String sscc, int? checkId, String mode) {
    _parcelId = parcelId;
    _sscc = sscc;
    _checkId = checkId;
    _mode = mode;
    _clear();
    ok(t('pcheck.started', {'sscc': _end(sscc)}));
  }

  void _clear() {
    _lines.clear();
    _order.clear();
    _unknown.clear();
    _result = null;
  }

  Future<void> _scanItem(String code) async {
    final sscc = ssccOf(code);
    if (sscc != null) {
      return sscc == _sscc ? ok(t('pcheck.same_parcel')) : fail(t('pcheck.other_parcel', {'sscc': _end(sscc)}));
    }
    if (!_items.containsKey(code)) {
      final s = await scanCode(_get, code, context: 'item'); // the server says what the code is (review v19 H1)
      _items[code] = s.kind == 'item' ? s.items.first : null;
    }
    final it = _items[code];
    if (it == null) {
      if (!_unknown.contains(code)) _unknown.add(code);
      return warn(t('pcheck.unknown_code', {'code': code}));
    }
    final id = it['item_id'] as int;
    final line = _lines.putIfAbsent(id, () => _Line(id, '${it['sku']}', '${it['name'] ?? ''}', '${it['uom'] ?? ''}'));
    _order
      ..remove(id)
      ..insert(0, id);
    if (_mode == 'items') {
      if (line.qty > 0) return ok(t('pcheck.again', {'sku': line.sku}));
      line.qty = 1;
      return ok(line.sku);
    }
    line.qty++;
    ok('${line.sku} · ${line.qty} ${line.uom}');
  }

  void _change(_Line l, int d) => setState(() {
        l.qty = (l.qty + d).clamp(0, 99999);
        if (l.qty == 0) {
          _lines.remove(l.itemId);
          _order.remove(l.itemId);
        }
      });

  Future<void> _finish() async {
    if (_lines.isEmpty && _unknown.isEmpty) {
      final yes = await askYesNo(t('pcheck.empty_q'),
          icon: Icons.inventory_2,
          careful: true,
          detail: t('pcheck.empty_detail'),
          yes: t('pcheck.finish'),
          no: t('common.cancel'));
      if (yes != true || !mounted) return;
    }
    await guard(() => _send(WorkStep('finish_parcel_check', {
          'parcel_id': _parcelId,
          'mode': _mode,
          'counts': [for (final l in _lines.values) {'item_id': l.itemId, 'qty': '${l.qty}'}],
          'codes': _unknown,
          'check_id': ?_checkId,
        })));
  }

  Future<void> _send(WorkStep step) async {
    final r = await run(step);
    if (r == null || !mounted) return;
    setState(() => _result = r);
    if (r['status'] == 'ok') {
      ok(t('pcheck.clean'), Cue.done);
    } else {
      warn(r['blocked'] == true ? t('pcheck.diff_blocked') : t('pcheck.diff'));
    }
  }

  /// Scanned goods not yet evaluated: they are only on the reader (systematic flow test: Back and "Other parcel"
  /// dropped them without a word).
  bool get _unsaved => _sscc != null && _result == null && (_lines.isNotEmpty || _unknown.isNotEmpty);

  Future<bool> _dropAsked() async {
    if (!_unsaved) return true;
    final drop = await askYesNo(t('pcheck.leave_q', {'sscc': _end(_sscc!)}),
        icon: Icons.delete_outline, careful: true, detail: t('pcheck.leave_detail'), yes: t('iss.leave_yes'), no: t('iss.leave_no'));
    return drop == true && mounted;
  }

  Future<void> _leave() async {
    if (await _dropAsked() && mounted) {
      setState(_clear);
      Navigator.pop(context);
    }
  }

  Future<void> _another() async {
    if (await _dropAsked()) await _next();
  }

  Future<void> _next() async {
    setState(() {
      _parcelId = null;
      _sscc = null;
      _checkId = null;
      _mode = 'items';
      _clear();
      error = null;
      info = null;
    });
    await guard(_load);
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final sscc = _sscc;
    final r = _result;
    return PopScope(
      canPop: !_unsaved,
      onPopInvokedWithResult: (didPop, _) {
        if (!didPop && !blocked) _leave();
      },
      child: WorkScaffold(
      title: t('pcheck.title'),
      busy: busy,
      error: error,
      actions: [
        if (sscc == null)
          IconButton(
              tooltip: t('common.refresh'),
              icon: const Icon(Icons.refresh),
              onPressed: busy ? null : () => guard(_load)),
      ],
      messages: messages(theme),
      scanBar: r != null
          ? null
          : sscc == null
              ? ScanBar(
                  prompt: t('pcheck.scan_parcel'),
                  kind: ScanKind.package,
                  title: t('pick.parcel_label'),
                  hint: t('pick.sscc_hint'),
                  keyboardType: TextInputType.number)
              : ScanBar(prompt: t('pcheck.scan_goods'), kind: ScanKind.article, title: ''),
      body: ListView(
        key: const Key('pcheck.list'),
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: sscc == null ? _first(theme) : (r == null ? _scanning(theme, sscc) : _outcome(theme, sscc, r)),
      ),
      secondary: [
        if (sscc != null && r == null) ...[
          OutlinedButton.icon(
            key: const Key('pcheck.clear'),
            onPressed: blocked || (_lines.isEmpty && _unknown.isEmpty) ? null : () => setState(_clear),
            icon: const Icon(Icons.restart_alt),
            label: Text(t('shelf.clear')),
          ),
          OutlinedButton.icon(
            key: const Key('pcheck.another'),
            onPressed: blocked ? null : _another,
            icon: const Icon(Icons.close),
            label: Text(t('pcheck.another')),
          ),
        ],
      ],
      primary: sscc == null
          ? null
          : r == null
              ? FilledButton.icon(
                  key: const Key('pcheck.finish'),
                  onPressed: blocked ? null : _finish,
                  icon: const Icon(Icons.fact_check),
                  label: Text(t('pcheck.finish').toUpperCase()))
              : FilledButton.icon(
                  key: const Key('pcheck.next'),
                  onPressed: blocked ? null : _next,
                  icon: const Icon(Icons.arrow_forward),
                  label: Text(t('pcheck.next').toUpperCase())),
      ),
    );
  }

  /// Before the label: what the office gave me, and how my own check goes (goods only or with pieces).
  List<Widget> _first(ThemeData theme) {
    final checks = _checks ?? const [];
    return [
      if (checks.isNotEmpty) ...[
        FieldLabel(t('pcheck.given')),
        for (final k in checks)
          Card(
            key: Key('pcheck.given.${k['check_id']}'),
            child: ListTile(
              leading: const Icon(Icons.assignment_outlined, size: 32),
              title: Text('${t('pick.l.parcel')} ${_end('${k['sscc']}')}', style: monoStyle(context, 20)),
              subtitle: Text([
                if (k['erp_doc_no'] != null) '${k['erp_doc_no']}',
                if (k['customer'] != null) '${k['customer']}',
                t(k['mode'] == 'qty' ? 'pcheck.mode_qty' : 'pcheck.mode_items'),
                if (k['mine'] != true) t('pcheck.anybody'),
                if ((k['note'] ?? '').toString().isNotEmpty) '„${k['note']}“',
                '${t('pcheck.from')} ${k['created_name']}',
              ].join(' · ')),
              onTap: busy ? null : () => _start(k),
            ),
          ),
        const SizedBox(height: 16),
      ],
      FieldLabel(t('pcheck.own')),
      const SizedBox(height: 6),
      SegmentedButton<String>(
        key: const Key('pcheck.mode'),
        segments: [
          ButtonSegment(value: 'items', icon: const Icon(Icons.view_week), label: Text(t('pcheck.mode_items'))),
          ButtonSegment(value: 'qty', icon: const Icon(Icons.pin), label: Text(t('pcheck.mode_qty'))),
        ],
        selected: {_mode},
        onSelectionChanged: (s) => setState(() => _mode = s.first),
      ),
      const SizedBox(height: 14),
      _note(theme, t('pcheck.note')),
    ];
  }

  List<Widget> _scanning(ThemeData theme, String sscc) {
    final c = context.stowColors;
    return [
      TaskCard(children: [
        FieldLabel(t('pick.l.parcel')),
        Text(_end(sscc),
            key: const Key('pcheck.sscc'), style: context.stowText.locationHero.copyWith(color: c.locationText)),
        const SizedBox(height: 6),
        Text(
            t(_mode == 'qty' ? 'pcheck.mode_qty' : 'pcheck.mode_items') +
                (_checkId != null ? ' · ${t('pcheck.given_one')}' : ''),
            key: const Key('pcheck.mode_text'),
            style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w700)),
        const SizedBox(height: 6),
        Text(t('pcheck.kinds', {'n': _lines.length}), key: const Key('pcheck.kinds'), style: const TextStyle(fontSize: 16)),
      ]),
      for (final id in _order)
        if (_lines[id] case final l?)
          Card(
            key: Key('pcheck.line.${l.itemId}'),
            child: Padding(
              padding: const EdgeInsets.fromLTRB(12, 8, 8, 8),
              child: Row(children: [
                Expanded(
                  child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                    Text(l.sku, style: monoStyle(context, 18)),
                    if (l.name.isNotEmpty) Text(l.name, maxLines: 2, overflow: TextOverflow.ellipsis),
                  ]),
                ),
                if (_mode == 'qty') ...[
                  IconButton(
                      key: Key('pcheck.minus.${l.itemId}'),
                      onPressed: blocked ? null : () => _change(l, -1),
                      icon: const Icon(Icons.remove_circle_outline, size: 32)),
                  Text('${l.qty} ${l.uom}',
                      key: Key('pcheck.qty.${l.itemId}'),
                      style: const TextStyle(fontSize: 22, fontWeight: FontWeight.w900)),
                  IconButton(
                      key: Key('pcheck.plus.${l.itemId}'),
                      onPressed: blocked ? null : () => _change(l, 1),
                      icon: const Icon(Icons.add_circle_outline, size: 32)),
                ] else
                  IconButton(
                      key: Key('pcheck.remove.${l.itemId}'),
                      tooltip: t('pcheck.remove'),
                      onPressed: blocked ? null : () => _change(l, -l.qty),
                      icon: const Icon(Icons.close)),
              ]),
            ),
          ),
      if (_unknown.isNotEmpty)
        Padding(
          padding: const EdgeInsets.only(top: 8),
          child: Text(t('pcheck.unknown_list', {'codes': _unknown.join(', ')}),
              key: const Key('pcheck.unknown'), style: theme.textTheme.bodyMedium),
        ),
      const SizedBox(height: 14),
      _note(theme, t('pcheck.blind')),
    ];
  }

  List<Widget> _outcome(ThemeData theme, String sscc, Map<String, dynamic> r) {
    final c = context.stowColors;
    final clean = r['status'] == 'ok';
    String qty(Object? q) => formatQty('$q');
    String head(Map<String, dynamic> x) => '${x['sku']}  ${x['name'] ?? ''}'.trim();
    final missing = (r['missing'] as List? ?? const []).cast<Map<String, dynamic>>();
    final extra = (r['extra'] as List? ?? const []).cast<Map<String, dynamic>>();
    final counts = (r['qty'] as List? ?? const []).cast<Map<String, dynamic>>();
    final unknown = (r['unknown'] as List? ?? const []).cast<String>();
    return [
      Text('${t('pick.l.parcel')} ${_end(sscc)}', style: monoStyle(context, 24, c.locationText)),
      const SizedBox(height: 10),
      Card(
        key: Key(clean ? 'pcheck.clean' : 'pcheck.diff'),
        color: clean ? c.doneBlock : c.warnContainer,
        child: Padding(
          padding: const EdgeInsets.all(18),
          child: Row(children: [
            Icon(clean ? Icons.check_circle : Icons.warning_amber, size: 52, color: clean ? Colors.white : c.warn),
            const SizedBox(width: 14),
            Expanded(
              child: Text(
                  clean ? t('pcheck.clean') : (r['blocked'] == true ? t('pcheck.diff_blocked') : t('pcheck.diff')),
                  style: TextStyle(
                      fontSize: clean ? 26 : 20,
                      fontWeight: FontWeight.w900,
                      color: clean ? Colors.white : c.onWarnContainer)),
            ),
          ]),
        ),
      ),
      _section('missing', t('pcheck.missing'), c.error,
          [for (final x in missing) '${head(x)} · ${qty(x['expected'])} ${x['uom'] ?? ''}']),
      _section('extra', t('pcheck.extra'), c.warn, [
        for (final x in extra) x['counted'] == null ? head(x) : '${head(x)} · ${qty(x['counted'])} ${x['uom'] ?? ''}'
      ]),
      _section('count', t('pcheck.count'), c.warn, [
        for (final x in counts)
          '${head(x)} · ${t('pcheck.count_line', {'counted': qty(x['counted']), 'expected': qty(x['expected'])})} '
              '${x['uom'] ?? ''}'
      ]),
      _section('unknown', t('shelf.unknown'), theme.colorScheme.outline, unknown),
      Padding(
        padding: const EdgeInsets.only(top: 12),
        child: Text(t('pcheck.ok_items', {'n': r['ok_items'] ?? 0}),
            key: const Key('pcheck.ok_items'), style: const TextStyle(fontSize: 17)),
      ),
    ];
  }

  Widget _section(String id, String title, Color border, List<String> lines) {
    if (lines.isEmpty) return const SizedBox.shrink();
    return Padding(
      padding: const EdgeInsets.only(top: 10),
      child: Container(
        key: Key('pcheck.$id'),
        decoration: BoxDecoration(
          border: Border.all(color: border, width: 3),
          borderRadius: BorderRadius.circular(14),
        ),
        padding: const EdgeInsets.all(12),
        child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Text('$title (${lines.length})', style: TextStyle(fontSize: 17, fontWeight: FontWeight.w800, color: border)),
          for (final l in lines)
            Padding(padding: const EdgeInsets.only(top: 6), child: Text(l, style: monoStyle(context, 17))),
        ]),
      ),
    );
  }

  Widget _note(ThemeData theme, String text) => Container(
        padding: const EdgeInsets.all(14),
        decoration: BoxDecoration(
          color: theme.colorScheme.surfaceContainer,
          borderRadius: BorderRadius.circular(14),
          border: Border.all(color: context.stowColors.disabled, width: 2),
        ),
        child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          const Icon(Icons.info_outline),
          const SizedBox(width: 12),
          Expanded(child: Text(text, style: const TextStyle(fontSize: 16, height: 1.45))),
        ]),
      );
}
