import 'package:flutter/material.dart';

import '../app_scope.dart';
import '../scan.dart';
import '../steps.dart';
import '../theme/stow_theme.dart';
import '../widgets/scan_bar.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';

/// Racks typed as "A B C", "A,B" or a range "A-D" → [A, B, C, D]; null when a part is not a rack name.
List<String>? parseRacks(String text) {
  final out = <String>[];
  for (final part in text.toUpperCase().split(RegExp(r'[\s,;]+')).where((p) => p.isNotEmpty)) {
    final range = RegExp(r'^([A-Z])-([A-Z])$').firstMatch(part);
    if (range != null) {
      final a = range.group(1)!.codeUnitAt(0), b = range.group(2)!.codeUnitAt(0);
      if (a > b) return null;
      for (var c = a; c <= b; c++) {
        out.add(String.fromCharCode(c));
      }
    } else if (RegExp(r'^[A-Z0-9]{1,6}$').hasMatch(part)) {
      out.add(part);
    } else {
      return null;
    }
  }
  return out.isEmpty ? null : out;
}

/// New places of the warehouse (role locations or admin, Z80): one place by scanning the code of its label (or
/// typing it), or a whole rack layout — racks × sections × shelves — shown first and then created all at once.
class LocationsScreen extends StatefulWidget {
  const LocationsScreen({super.key});

  @override
  State<LocationsScreen> createState() => _LocationsScreenState();
}

class _LocationsScreenState extends State<LocationsScreen> with ScanListener, WorkSteps {
  bool _layout = false;
  List<Map<String, dynamic>> _zones = const [];
  final _zone = TextEditingController();
  String? _code; // one place: the scanned code
  final _racks = TextEditingController();
  final _sections = TextEditingController(text: '0');
  final _shelves = TextEditingController(text: '1');
  Map<String, dynamic>? _preview; // layout: the codes and conflicts the server would create
  bool _loaded = false;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (!_loaded) {
      _loaded = true;
      _loadZones();
    }
  }

  @override
  void dispose() {
    for (final c in [_zone, _racks, _sections, _shelves]) {
      c.dispose();
    }
    super.dispose();
  }

  Future<void> _loadZones() async {
    try {
      final r = await withSession(context, (s) => s.api!.get('/v1/zones', token: s.token));
      if (mounted) setState(() => _zones = (r['rows'] as List).cast<Map<String, dynamic>>());
    } catch (_) {
      // the list only helps to pick a zone; typing it works without it
    }
  }

  @override
  Future<void> retry() async {
    final step = pending;
    if (step != null) await _send(step);
  }

  @override
  void onScan(Scan scan) {
    if (blocked) return;
    final code = scan.code.trim().toUpperCase();
    if (code.isEmpty) return;
    if (_layout) setState(() => _layout = false);
    setState(() => _code = code);
    ok();
  }

  String get _zoneCode => _zone.text.trim().toUpperCase();

  /// The warehouse of the zone when it already exists (the server needs it only when there are more warehouses).
  Map<String, Object?> get _where {
    final z = _zones.where((z) => '${z['code']}' == _zoneCode).firstOrNull;
    return {'zone_code': _zoneCode, if (z != null) 'warehouse_id': z['warehouse_id']};
  }

  Future<void> _createOne() async {
    if (_zoneCode.isEmpty) return fail(t('loc.need_zone'));
    if (_code == null) return fail(t('loc.need_code'));
    await _send(WorkStep('create_location', {..._where, 'code': _code}));
  }

  Map<String, Object?>? get _template {
    final racks = parseRacks(_racks.text);
    final sections = int.tryParse(_sections.text.trim().isEmpty ? '0' : _sections.text.trim());
    final shelves = int.tryParse(_shelves.text.trim());
    if (racks == null || sections == null || shelves == null) return null;
    return {'racks': racks, 'sections': sections, 'shelves': shelves};
  }

  Future<void> _showCodes() async {
    if (_zoneCode.isEmpty) return fail(t('loc.need_zone'));
    final template = _template;
    if (template == null) return fail(t('loc.bad_layout'));
    await _send(WorkStep('create_locations', {..._where, 'template': template, 'preview': true}));
  }

  Future<void> _createLayout() async {
    final p = _preview!;
    final n = (p['codes'] as List).length;
    final yes = await askYesNo(t('loc.create_q', {'n': '$n', 'zone': '${p['zone_code']}'}));
    if (yes != true || !mounted) return;
    await _send(WorkStep('create_locations', {..._where, 'codes': p['codes']}));
  }

  Future<void> _send(WorkStep step) async {
    Map<String, dynamic>? r;
    await guard(() async => r = await run(step));
    if (r == null || !mounted) return;
    final res = r!;
    if (step.command == 'create_location') {
      setState(() => _code = null);
      ok(t('loc.created', {'code': '${res['code']}'}));
    } else if (step.args['preview'] == true) {
      setState(() => _preview = res);
      ok();
    } else {
      setState(() => _preview = null);
      ok(t('loc.created_n', {'n': '${res['created']}'}));
    }
    if (res['zone_created'] == true) _loadZones();
  }

  void _changed() {
    if (_preview != null) setState(() => _preview = null);
  }

  Widget _numberField(Key key, TextEditingController c, String label) => TextField(
        key: key,
        controller: c,
        enabled: !blocked,
        keyboardType: TextInputType.number,
        decoration: InputDecoration(labelText: label),
        onChanged: (_) => _changed(),
      );

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final loc = context.stowColors.locationText;
    final p = _preview;
    final codes = (p?['codes'] as List?)?.cast<String>() ?? const <String>[];
    final conflicts = (p?['conflicts'] as List?)?.cast<Map<String, dynamic>>() ?? const [];
    return WorkScaffold(
      title: t('loc.title'),
      busy: busy,
      error: error,
      messages: messages(theme),
      scanBar: _layout ? null : ScanBar(prompt: t('loc.scan_code'), kind: ScanKind.location, target: _code),
      body: ListView(
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: [
          SegmentedButton<bool>(
            key: const Key('loc.mode'),
            segments: [
              ButtonSegment(value: false, label: Text(t('loc.single'), key: const Key('loc.one'))),
              ButtonSegment(value: true, label: Text(t('loc.layout'), key: const Key('loc.layout'))),
            ],
            selected: {_layout},
            onSelectionChanged: blocked ? null : (v) => setState(() => _layout = v.first),
          ),
          const SizedBox(height: 16),
          TextField(
            key: const Key('loc.zone'),
            controller: _zone,
            enabled: !blocked,
            textCapitalization: TextCapitalization.characters,
            decoration: InputDecoration(labelText: t('loc.zone')),
            onChanged: (_) => _changed(),
          ),
          if (_zones.isNotEmpty) ...[
            const SizedBox(height: 8),
            Wrap(spacing: 8, runSpacing: 8, children: [
              for (final z in _zones)
                ChoiceChip(
                  key: Key('loc.zone.${z['code']}'),
                  label: Text('${z['code']} · ${z['locations']}'),
                  selected: _zoneCode == '${z['code']}',
                  onSelected: blocked
                      ? null
                      : (_) => setState(() {
                            _zone.text = '${z['code']}';
                            _preview = null;
                          }),
                ),
            ]),
          ],
          if (_layout) ...[
            const SizedBox(height: 16),
            TextField(
              key: const Key('loc.racks'),
              controller: _racks,
              enabled: !blocked,
              textCapitalization: TextCapitalization.characters,
              decoration: InputDecoration(labelText: t('loc.racks')),
              onChanged: (_) => _changed(),
            ),
            const SizedBox(height: 12),
            Row(children: [
              Expanded(child: _numberField(const Key('loc.sections'), _sections, t('loc.sections'))),
              const SizedBox(width: 12),
              Expanded(child: _numberField(const Key('loc.shelves'), _shelves, t('loc.shelves'))),
            ]),
            if (p != null) ...[
              const SizedBox(height: 16),
              TaskCard(padding: const EdgeInsets.all(14), children: [
                Text(
                  t('loc.summary', {'n': '${codes.length}', 'first': codes.first, 'last': codes.last}),
                  key: const Key('loc.summary'),
                  style: monoStyle(context, 18, loc),
                ),
                if (conflicts.isNotEmpty) ...[
                  const SizedBox(height: 8),
                  Text(
                    t('loc.conflicts', {'codes': conflicts.map((c) => c['code']).join(', ')}),
                    key: const Key('loc.conflicts'),
                    style: TextStyle(fontSize: 16, fontWeight: FontWeight.w700, color: context.stowColors.error),
                  ),
                ],
              ]),
            ],
          ],
        ],
      ),
      primary: !_layout
          ? FilledButton.icon(
              key: const Key('loc.create'),
              onPressed: blocked || _code == null ? null : _createOne,
              icon: const Icon(Icons.add_location_alt_outlined),
              label: Text(t('loc.create').toUpperCase()),
            )
          : (p == null || conflicts.isNotEmpty
              ? FilledButton.icon(
                  key: const Key('loc.preview'),
                  onPressed: blocked ? null : _showCodes,
                  icon: const Icon(Icons.visibility_outlined),
                  label: Text(t('loc.preview').toUpperCase()),
                )
              : FilledButton.icon(
                  key: const Key('loc.create_n'),
                  onPressed: blocked ? null : _createLayout,
                  icon: const Icon(Icons.add_location_alt_outlined),
                  label: Text(t('loc.create_n', {'n': '${codes.length}'}).toUpperCase()),
                )),
    );
  }
}
