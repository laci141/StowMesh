import 'dart:math';

import 'package:flutter/material.dart';

import '../app_scope.dart';
import '../sound.dart';
import '../steps.dart';
import '../theme/stow_theme.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';

/// People and their rights (role admin, Z80): the list, a new person, name, roles, switched off, a new PIN.
/// The server refuses to take the own admin role or to switch oneself off; service accounts are only shown.
class UsersScreen extends StatefulWidget {
  const UsersScreen({super.key});

  @override
  State<UsersScreen> createState() => _UsersScreenState();
}

const pinMinLength = 6;
final _loginForm = RegExp(r'^[A-Za-z0-9._-]{2,64}$');

class _UsersScreenState extends State<UsersScreen> with WorkSteps {
  List<Map<String, dynamic>>? _rows;
  List<String> _assignable = const [];
  int? _me;
  bool _loadFailed = false;
  bool _loaded = false;

  Map<String, dynamic>? _edit; // the person being edited; {} = a new one; null = the list
  final _login = TextEditingController();
  final _name = TextEditingController();
  final _pin = TextEditingController();
  Set<String> _roles = {};
  bool _active = true;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (!_loaded) {
      _loaded = true;
      _load();
    }
  }

  @override
  void dispose() {
    for (final c in [_login, _name, _pin]) {
      c.dispose();
    }
    super.dispose();
  }

  Future<void> _load() async {
    await guard(() async {
      try {
        final r = await withSession(context, (s) => s.api!.get('/v1/users', token: s.token));
        if (!mounted) return;
        setState(() {
          _rows = (r['rows'] as List).cast<Map<String, dynamic>>();
          _assignable = (r['roles_assignable'] as List).cast<String>();
          _me = r['me'] as int?;
          _loadFailed = false;
        });
      } catch (_) {
        _loadFailed = true;
        rethrow;
      }
    });
  }

  @override
  bool get canReload => _loadFailed;

  @override
  Future<void> retry() async {
    final step = pending;
    if (step != null) return _save(step);
    await _load();
  }

  void _open(Map<String, dynamic> u) {
    setState(() {
      _edit = u;
      _login.text = '${u['login'] ?? ''}';
      _name.text = '${u['display_name'] ?? ''}';
      _pin.clear();
      _roles = {...((u['roles'] as List?) ?? const []).cast<String>()};
      _active = u['is_active'] as bool? ?? true;
      error = null;
      info = null;
    });
  }

  void _close() => setState(() {
    _edit = null;
    _pin.clear();
  });

  bool get _isNew => _edit != null && _edit!['user_id'] == null;
  bool get _isMe => _edit != null && _edit!['user_id'] == _me;

  Future<void> _saveTapped() async {
    final login = _login.text.trim();
    if (!_loginForm.hasMatch(login)) return fail(t('usr.bad_login'));
    if (_name.text.trim().isEmpty) return fail(t('usr.need_name'));
    await _save(
      WorkStep('save_user', {
        'login': login,
        'name': _name.text.trim(),
        'roles': _assignable.where(_roles.contains).toList(),
        'is_active': _active,
      }),
    );
  }

  Future<void> _save(WorkStep step) async {
    Map<String, dynamic>? r;
    await guard(() async => r = await run(step));
    if (r == null || !mounted) return;
    final res = r!;
    final login = '${res['login']}';
    final row = _rows?.where((u) => u['login'] == login).firstOrNull;
    setState(() {
      if (row != null) {
        row.addAll({'display_name': step.args['name'], 'roles': res['roles'], 'is_active': res['is_active']});
      } else {
        _rows = [
          ...?_rows,
          {
            'user_id': res['user_id'],
            'login': login,
            'display_name': step.args['name'],
            'roles': res['roles'],
            'is_active': res['is_active'],
            'has_pin': false,
          },
        ];
      }
      _edit = _rows!.firstWhere((u) => u['login'] == login);
    });
    ok(t(res['created'] == true ? 'usr.created' : 'usr.saved', {'login': login}));
  }

  void _generatePin() {
    final rnd = Random.secure();
    setState(() => _pin.text = List.generate(pinMinLength, (_) => rnd.nextInt(10)).join());
  }

  Future<void> _setPin() async {
    final pin = _pin.text.trim();
    if (!RegExp(r'^\d+$').hasMatch(pin) || pin.length < pinMinLength || pin.length > 32) {
      return fail(t('usr.pin_short', {'n': '$pinMinLength'}));
    }
    if (_isMe) {
      final yes = await askYesNo(t('usr.own_pin_q'), careful: true);
      if (yes != true || !mounted) return;
    }
    final login = '${_edit!['login']}';
    var done = false;
    await guard(() async {
      await withSession(
        context,
        (s) => s.api!.post('/v1/users/${Uri.encodeComponent(login)}/pin', token: s.token, body: {'pin': pin}),
      );
      done = true;
    });
    if (!done || !mounted) return;
    setState(() {
      _edit!['has_pin'] = true;
      _pin.clear();
    });
    ok(t('usr.pin_set', {'login': login, 'pin': pin}), Cue.ok, t('usr.pin_set', {'login': login, 'pin': '•'}));
  }

  String _roleNames(List roles) => roles.isEmpty ? t('usr.no_roles') : roles.map((r) => t('role.$r')).join(', ');

  Widget _list(ThemeData theme) {
    final rows = _rows ?? const [];
    return ListView(
      padding: const EdgeInsets.all(StowSizes.screenPadding),
      children: [
        for (final u in rows)
          Padding(
            padding: const EdgeInsets.only(bottom: 10),
            child: InkWell(
              key: Key('usr.row.${u['login']}'),
              onTap: blocked || u['service'] == true ? null : () => _open(u),
              child: TaskCard(
                padding: const EdgeInsets.all(14),
                children: [
                  Text(
                    '${u['display_name']} · ${u['login']}',
                    style: TextStyle(
                      fontSize: 18,
                      fontWeight: FontWeight.w700,
                      decoration: u['is_active'] == true ? null : TextDecoration.lineThrough,
                    ),
                  ),
                  const SizedBox(height: 4),
                  Text(
                    [
                      if (u['service'] == true) t('usr.service') else _roleNames(u['roles'] as List),
                      if (u['is_active'] != true) t('usr.inactive'),
                      if (u['service'] != true && u['has_pin'] != true) t('usr.no_pin'),
                    ].join(' · '),
                    key: Key('usr.roles.${u['login']}'),
                    style: theme.textTheme.bodyMedium,
                  ),
                ],
              ),
            ),
          ),
      ],
    );
  }

  Widget _form(ThemeData theme) {
    return ListView(
      padding: const EdgeInsets.all(StowSizes.screenPadding),
      children: [
        TextField(
          key: const Key('usr.login'),
          controller: _login,
          enabled: _isNew && !blocked,
          autocorrect: false,
          decoration: InputDecoration(labelText: t('usr.login')),
        ),
        const SizedBox(height: 12),
        TextField(
          key: const Key('usr.name'),
          controller: _name,
          enabled: !blocked,
          textCapitalization: TextCapitalization.words,
          decoration: InputDecoration(labelText: t('usr.name')),
        ),
        const SizedBox(height: 16),
        Text(t('usr.roles'), style: theme.textTheme.titleMedium),
        const SizedBox(height: 8),
        Wrap(
          spacing: 8,
          runSpacing: 8,
          children: [
            for (final r in _assignable)
              FilterChip(
                key: Key('usr.role.$r'),
                label: Text(t('role.$r')),
                selected: _roles.contains(r),
                onSelected: blocked ? null : (v) => setState(() => v ? _roles.add(r) : _roles.remove(r)),
              ),
          ],
        ),
        const SizedBox(height: 8),
        SwitchListTile(
          key: const Key('usr.active'),
          contentPadding: EdgeInsets.zero,
          title: Text(t('usr.active')),
          value: _active,
          onChanged: blocked ? null : (v) => setState(() => _active = v),
        ),
        if (!_isNew) ...[
          const Divider(height: 32),
          TextField(
            key: const Key('usr.pin'),
            controller: _pin,
            enabled: !blocked,
            keyboardType: TextInputType.number,
            decoration: InputDecoration(
              labelText: t('usr.pin'),
              suffixIcon: IconButton(
                key: const Key('usr.pin_generate'),
                tooltip: t('usr.pin_generate'),
                onPressed: blocked ? null : _generatePin,
                icon: const Icon(Icons.casino_outlined),
              ),
            ),
          ),
          const SizedBox(height: 8),
          OutlinedButton.icon(
            key: const Key('usr.set_pin'),
            onPressed: blocked ? null : _setPin,
            icon: const Icon(Icons.pin_outlined),
            label: Text(t('usr.set_pin')),
          ),
        ],
      ],
    );
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final editing = _edit != null;
    return PopScope(
      canPop: !editing,
      onPopInvokedWithResult: (didPop, _) {
        if (!didPop && !blocked) _close();
      },
      child: WorkScaffold(
        title: editing ? (_isNew ? t('usr.new') : '${_edit!['display_name']}') : t('usr.title'),
        busy: busy,
        error: error,
        messages: messages(theme),
        body: editing ? _form(theme) : _list(theme),
        primary: editing
            ? FilledButton.icon(
                key: const Key('usr.save'),
                onPressed: blocked ? null : _saveTapped,
                icon: const Icon(Icons.save_outlined),
                label: Text(t('usr.save').toUpperCase()),
              )
            : FilledButton.icon(
                key: const Key('usr.add'),
                onPressed: blocked || _rows == null ? null : () => _open({}),
                icon: const Icon(Icons.person_add_alt_1_outlined),
                label: Text(t('usr.new').toUpperCase()),
              ),
      ),
    );
  }
}
