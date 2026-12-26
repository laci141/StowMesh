import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../app_scope.dart';
import '../scan.dart';
import '../session.dart';
import '../theme/activity.dart';
import '../theme/stow_theme.dart';
import '../ui_log.dart';
import '../update.dart';
import '../version.dart';
import '../widgets/language_button.dart';
import '../widgets/queue_badge.dart';
import '../widgets/scan_bar.dart';
import '../widgets/work_steps.dart';
import 'count.dart';
import 'issue.dart';
import 'loans.dart';
import 'locations.dart';
import 'merge.dart';
import 'new_goods.dart';
import 'my_history.dart';
import 'my_run.dart';
import 'pick_list.dart';
import 'putaway.dart';
import 'receive.dart';
import 'receive_free.dart';
import 'returns.dart';
import 'info.dart';
import 'parcel_check.dart';
import 'shelf_check.dart';
import 'sound_settings.dart';
import 'users.dart';

class _Entry {
  const _Entry(this.label, this.activity, this.icon, this.command, this.open, [this.waiting, this.countKey]);

  final String label;
  final StowActivity activity;
  final IconData icon;
  final String command; // shown only to people allowed to call this command ('' = read only, everybody)
  final WidgetBuilder open;
  final Future<int> Function(Session s)? waiting; // how much work waits (number on the tile)
  final String? countKey; // text of that number, e.g. home.pick → "3 tasks"
}

Future<int> _rows(Session s, String path, [Map<String, Object?>? query]) async =>
    ((await s.api!.get(path, token: s.token, query: query))['rows'] as List).length;

// the most frequent work first (paper test 16.12.); a run and the merge place come only where the warehouse builds runs
// (the server leaves their commands out of /me otherwise)
final _entries = [
  _Entry(
    'menu.pick',
    StowActivity.pick,
    Icons.shopping_basket_outlined,
    'pick',
    (_) => const PickListScreen(),
    (s) => _rows(s, '/v1/work/pick/orders'),
    'pick.docs',
  ),
  _Entry(
    'menu.run',
    StowActivity.pick,
    Icons.route_outlined,
    'take_next_run',
    (_) => const MyRunScreen(),
    (s) => _rows(s, '/v1/runs', {'status': 'open'}),
    'home.run',
  ),
  _Entry(
    'menu.merge',
    StowActivity.pick,
    Icons.call_merge,
    'merge_order',
    (_) => const MergeScreen(),
    (s) => _rows(s, '/v1/work/merge'),
    'home.merge',
  ),
  _Entry(
    'menu.pcheck',
    StowActivity.pick,
    Icons.fact_check_outlined,
    'finish_parcel_check',
    (_) => const ParcelCheckScreen(),
    (s) => _rows(s, '/v1/work/parcel-checks'),
    'home.pcheck',
  ),
  _Entry('menu.history', StowActivity.shelf, Icons.history, '', (_) => const MyHistoryScreen()), // 18.12.
  _Entry(
    'menu.putaway',
    StowActivity.putaway,
    Icons.forklift,
    'putaway',
    (_) => const PutawayScreen(),
    (s) async {
      // everything waiting: one COUNT on the server, no list and no suggestions (review v19 V5, #2 A4)
      final r = await s.api!.get('/v1/work/putaway/count', token: s.token);
      return r['total'] as int;
    },
    'home.putaway',
  ),
  _Entry(
    'menu.count',
    StowActivity.count,
    Icons.checklist,
    'count_scan',
    (_) => const CountListScreen(),
    (s) => _rows(s, '/v1/work/count'),
    'home.count',
  ),
  _Entry(
    'menu.receive',
    StowActivity.receive,
    Icons.local_shipping_outlined,
    'receive',
    (_) => const ReceiveListScreen(),
    (s) => _rows(s, '/v1/inbound-orders', {
      'status': ['expected', 'receiving'],
      'kind': ['purchase', 'transfer_in'],
      'limit': 200,
    }),
    'home.receive',
  ),
  _Entry(
    'menu.returns',
    StowActivity.returns,
    Icons.assignment_return_outlined,
    'receive_return',
    (_) => const ReturnsListScreen(),
    (s) => _rows(s, '/v1/inbound-orders', {
      'kind': 'customer_return',
      'status': ['expected', 'receiving'],
      'limit': 200,
    }),
    'home.returns',
  ),
  _Entry(
    'menu.loans',
    StowActivity.loans,
    Icons.handyman_outlined,
    'lend',
    (_) => const LoansScreen(),
    (s) => _rows(s, '/v1/loans', {'status': 'open', 'limit': 500}),
    'home.loans',
  ),
  _Entry('menu.receive_free', StowActivity.receive, Icons.move_to_inbox_outlined, 'receive_free',
      (_) => const ReceiveFreeScreen()),
  _Entry('menu.new_goods', StowActivity.receive, Icons.add_a_photo_outlined, 'capture_new_goods',
      (_) => const NewGoodsScreen()), // Z86
  _Entry('menu.issue', StowActivity.issue, Icons.outbox_outlined, 'issue_stock', (_) => const IssueScreen()),
  _Entry('menu.info', StowActivity.shelf, Icons.info_outline, '', (_) => const InfoScreen()), // P3.2
  _Entry('menu.shelf', StowActivity.shelf, Icons.document_scanner_outlined, '', (_) => const ShelfCheckScreen()),
  _Entry('menu.locations', StowActivity.shelf, Icons.add_location_alt_outlined, 'create_location',
      (_) => const LocationsScreen()),
  _Entry('menu.users', StowActivity.shelf, Icons.manage_accounts_outlined, 'save_user', (_) => const UsersScreen()),
];

/// [style] made smaller when the longest word of [text] would not fit [width] at the device font size — a long
/// word (e.g. the Slovak for "Picking") would otherwise break in the middle.
TextStyle _fitWords(BuildContext context, String text, TextStyle style, double width) {
  final full = Theme.of(context).textTheme.bodyMedium!.merge(style); // as the Text in the Card will draw it
  var need = 0.0;
  for (final word in text.split(RegExp(r'\s+'))) {
    final painter = TextPainter(
      text: TextSpan(text: word, style: full),
      textDirection: Directionality.of(context),
      textScaler: MediaQuery.textScalerOf(context),
    )..layout();
    if (painter.width > need) need = painter.width;
    painter.dispose();
  }
  return need <= width ? style : style.copyWith(fontSize: style.fontSize! * width / need * 0.98);
}

/// Tiles of the work the logged-in person may do, each with how much of it waits.
class HomeScreen extends StatefulWidget {
  const HomeScreen({super.key});

  @override
  State<HomeScreen> createState() => _HomeScreenState();
}

class _HomeScreenState extends State<HomeScreen> with ScanListener {
  final _update = GlobalKey<UpdateBannerState>();
  final Map<String, int> _waiting = {};
  bool _loaded = false;
  bool _retrying = false;

  /// A scan on the menu does nothing — said so (pilot 16.12.: a parcel label scanned here, no answer).
  @override
  void onScan(Scan scan) => sayNotHere(context, App.of(context).t('home.scan_first'));

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (!_loaded) {
      _loaded = true;
      _refresh();
    }
  }

  /// Commands again (the menu follows a new version without logging out) and the numbers on the tiles.
  Future<void> _refresh() async {
    final s = App.of(context).session;
    await s.refresh();
    if (!mounted || s.stage != Stage.loggedIn) return;
    await Future.wait([
      for (final e in _entries)
        if (e.waiting != null && (e.command.isEmpty || s.can(e.command)))
          // without network the number goes off the tile (the then must give the future's type, review run 260)
          e.waiting!(s).then<void>((n) => _waiting[e.label] = n, onError: (_) => _waiting.remove(e.label)),
    ]);
    if (mounted) setState(() {});
  }

  Future<void> _open(_Entry e) async {
    final theme = e.activity.theme(Theme.of(context));
    await Navigator.push(
      context,
      MaterialPageRoute(
        builder: (c) => Theme(data: theme, child: e.open(c)),
      ),
    );
    if (mounted) _refresh();
  }

  @override
  Widget build(BuildContext context) {
    final s = App.of(context).session;
    final entries = [
      for (final e in _entries)
        if (e.command.isEmpty || s.can(e.command)) e,
    ];
    return Scaffold(
      body: RefreshIndicator(
        onRefresh: _refresh,
        child: ListView(
          physics: const AlwaysScrollableScrollPhysics(),
          padding: EdgeInsets.zero,
          children: [
            _header(context),
            UpdateBanner(key: _update),
            if (s.notice != null) _notice(context, s),
            // Two tiles per row, as tall as the longer one needs: a larger font on the device grows the tile
            // instead of cutting its text off (pilot Zebra 11.12.: "Connection point / nothing waiting").
            for (var i = 0; i < entries.length; i += 2)
              Padding(
                padding: EdgeInsets.fromLTRB(16, i == 0 ? 16 : 12, 16, i + 2 >= entries.length ? 16 : 0),
                child: IntrinsicHeight(
                  child: Row(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      Expanded(child: _tile(context, entries[i])),
                      const SizedBox(width: 12),
                      Expanded(child: i + 1 < entries.length ? _tile(context, entries[i + 1]) : const SizedBox()),
                    ],
                  ),
                ),
              ),
          ],
        ),
      ),
    );
  }

  Future<void> _dropElsewhere(BuildContext context, Session s) async {
    final t = App.of(context).t;
    final yes = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        content: Text(t('home.elsewhere_drop_q', {'n': s.stepsElsewhere}), style: Theme.of(ctx).textTheme.titleLarge),
        actions: [
          TextButton(onPressed: () => Navigator.pop(ctx, false), child: Text(t('common.cancel'))),
          FilledButton(
              key: const Key('home.elsewhere_drop_yes'),
              onPressed: () => Navigator.pop(ctx, true),
              child: Text(t('offline.discard'))),
        ],
      ),
    );
    if (yes != true) return;
    uiLog.add('msg', {'level': 'queue_elsewhere_drop', 'n': s.stepsElsewhere});
    await s.dropElsewhere();
  }

  /// What happened to the step kept from before the logout (review v16 A6); stays until dismissed.
  Widget _notice(BuildContext context, Session s) {
    final t = App.of(context).t;
    final c = context.stowColors;
    final (code, e) = s.notice!;
    final ok = code == 'unsent_ok';
    final fg = ok ? Colors.white : c.onWarnContainer;
    return Material(
      color: ok ? c.doneBlock : c.warnContainer,
      child: Padding(
        padding: const EdgeInsets.fromLTRB(16, 10, 4, 10),
        child: Row(children: [
          Icon(ok ? Icons.check_circle : Icons.warning, size: 30, color: fg),
          const SizedBox(width: 12),
          Expanded(
            child: Text(t('home.$code', {'error': e == null ? '' : errorMessage(t, e), 'n': s.stepsElsewhere}),
                key: const Key('home.notice'),
                style: TextStyle(fontSize: 17, fontWeight: FontWeight.w800, color: fg)),
          ),
          // the kept step with its own id (review v17 V5); a new step would write it twice if the first one passed
          if (const {'unsent_unknown', 'unsent_left', 'unsent_not_kept'}.contains(code) && s.unsent != null)
            TextButton(
              key: const Key('home.notice_retry'),
              style: TextButton.styleFrom(foregroundColor: fg),
              onPressed: _retrying
                  ? null
                  : () async {
                      setState(() => _retrying = true);
                      await s.retryUnsent();
                      if (mounted) setState(() => _retrying = false);
                    },
              child: Text(t('home.unsent_retry'), style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w800)),
            ),
          // steps of a trial that ended would be said at each login: a lead may drop them (review v21 A8)
          if (code == 'queue_elsewhere' && (s.roles.contains('supervisor') || s.roles.contains('admin')))
            TextButton(
              key: const Key('home.notice_drop'),
              style: TextButton.styleFrom(foregroundColor: fg),
              onPressed: () => _dropElsewhere(context, s),
              child: Text(t('offline.discard'), style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w800)),
            ),
          // the kept step waits in "Not through" then: only a drop there settles it (review run 353)
          IconButton(
            key: const Key('home.notice_close'),
            color: fg,
            icon: const Icon(Icons.close),
            onPressed: () async {
              if (code.startsWith('unsent') && !await s.setUnsentAside()) return;
              if (!code.startsWith('unsent') || s.unsent == null) s.notice = null; // else the next one, left behind it
              if (mounted) setState(() {});
            },
          ),
        ]),
      ),
    );
  }

  /// One thin dark line (paper test 16.12.: the big greeting took half the screen and the picker does not need it):
  /// the version of the app, who is logged in after a tap, language, log out. The tiles show the waiting work.
  Widget _header(BuildContext context) {
    final app = App.of(context);
    final t = app.t;
    final s = app.session;
    const white = Colors.white;
    return AnnotatedRegion<SystemUiOverlayStyle>(
      value: SystemUiOverlayStyle.light,
      child: Container(
        color: const Color(0xFF0B0F0D),
        padding: EdgeInsets.fromLTRB(4, MediaQuery.paddingOf(context).top, 8, 0),
        child: IconTheme.merge(
          data: const IconThemeData(color: white),
          child: Row(children: [
            Expanded(
              child: InkWell(
                key: const Key('home.who'),
                onTap: () => _who(context),
                child: ConstrainedBox(
                  constraints: const BoxConstraints(minHeight: StowSizes.touchMin),
                  child: Row(children: [
                    const SizedBox(width: 8),
                    const Icon(Icons.account_circle, size: 26),
                    const SizedBox(width: 8),
                    Flexible(
                      child: Text(t('home.version', {'version': appVersion}),
                          key: const Key('home.version'),
                          overflow: TextOverflow.ellipsis,
                          style: TextStyle(fontSize: 14, color: white.withValues(alpha: 0.75))),
                    ),
                  ]),
                ),
              ),
            ),
            const Flexible(child: QueueBadge()), // a long "no network · 12" shortens, it never pushes the menu out
            const LanguageButton(),
            PopupMenuButton<String>(
              key: const Key('home.menu'),
              tooltip: t('home.menu'),
              icon: const Icon(Icons.more_vert, size: 30),
              iconColor: white,
              onSelected: (v) => switch (v) {
                'settings' => Navigator.push(
                    context, MaterialPageRoute<void>(builder: (_) => const SoundSettingsScreen())),
                'update' => _checkUpdate(context),
                _ => _logout(context, s),
              },
              itemBuilder: (_) => [
                _menuItem('settings', 'home.settings', Icons.settings, t('home.settings')),
                _menuItem('update', 'home.check_update', Icons.system_update, t('home.check_update')),
                _menuItem('logout', 'home.logout', Icons.logout, t('home.logout')),
              ],
            ),
          ]),
        ),
      ),
    );
  }

  /// Steps still on the device go only after the next login of the same person — said before the logout, so the
  /// reader is not handed over or put away with them (review v20 A22).
  Future<void> _logout(BuildContext context, Session s) async {
    final t = App.of(context).t;
    if (s.queue.waiting > 0) await s.flushQueue().timeout(const Duration(seconds: 5), onTimeout: () {});
    if (!context.mounted) return;
    final left = s.queue.length + s.unsentGoods;
    if (left > 0) {
      final yes = await showDialog<bool>(
        context: context,
        builder: (ctx) => AlertDialog(
          content: Text(t('offline.logout_q', {'n': left}),
              key: const Key('home.logout_q'), style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w700)),
          actions: [
            TextButton(
                key: const Key('home.logout_yes'),
                onPressed: () => Navigator.pop(ctx, true),
                child: Text(t('home.logout'))),
            FilledButton(onPressed: () => Navigator.pop(ctx, false), child: Text(t('common.cancel'))),
          ],
        ),
      );
      if (yes != true) return;
    }
    await s.logout();
  }

  /// ⋮ → Check for updates: a newer app shows the update band on top, otherwise a short line says why not.
  Future<void> _checkUpdate(BuildContext context) async {
    final t = App.of(context).t;
    final messenger = ScaffoldMessenger.of(context);
    final found = await _update.currentState?.check();
    if (found == true) return;
    messenger
      ..hideCurrentSnackBar()
      ..showSnackBar(SnackBar(
          key: const Key('home.update_result'),
          content: Text(found == false ? t('update.newest', {'version': appVersion}) : t('update.check_failed'))));
  }

  static PopupMenuItem<String> _menuItem(String value, String key, IconData icon, String label) => PopupMenuItem(
        key: Key(key),
        value: value,
        height: 56,
        child: Row(children: [
          Icon(icon, size: 28),
          const SizedBox(width: 16),
          Flexible(child: Text(label, style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w700))),
        ]),
      );

  /// Who is logged in and which build runs — after a tap on the line.
  Future<void> _who(BuildContext context) {
    final app = App.of(context);
    final t = app.t;
    final u = app.session.user;
    return showModalBottomSheet<void>(
      context: context,
      showDragHandle: true,
      builder: (ctx) => SafeArea(
        child: Padding(
          padding: const EdgeInsets.fromLTRB(24, 0, 24, 24),
          child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(t('home.who'), style: TextStyle(fontSize: 15, color: Theme.of(ctx).colorScheme.onSurfaceVariant)),
            Text(u?.displayName ?? '', key: const Key('home.name'),
                style: const TextStyle(fontSize: 26, fontWeight: FontWeight.w900)),
            const SizedBox(height: 16),
            Text(appCommit.isEmpty
                ? t('home.version', {'version': appVersion})
                : '${t('home.version', {'version': appVersion})} · $appCommit'),
          ]),
        ),
      ),
    );
  }

  Widget _tile(BuildContext context, _Entry e) {
    final t = App.of(context).t;
    final cs = Theme.of(context).colorScheme;
    final a = e.activity;
    final n = _waiting[e.label];
    final idle = n == 0; // nothing waits: light tile, the colour only in the icon
    final fg = idle ? cs.onSurface : Colors.white;
    final sub = e.waiting == null
        ? t('home.anytime')
        : (n == null ? '' : (idle ? t('home.nothing') : t.n(e.countKey!, n)));
    final small = isCompact(context); // a reader: two tiles of 150 dp side by side
    final pad = small ? 10.0 : 16.0;
    // half of the screen less the paddings, the gap and the card margins (4 dp each side)
    final width = (MediaQuery.sizeOf(context).width - 32 - 12) / 2 - 8 - 2 * pad;
    final titleStyle = _fitWords(
      context,
      t(e.label),
      TextStyle(fontSize: small ? 17 : 21, height: 1.15, fontWeight: FontWeight.w800, color: fg),
      width,
    );
    final content = Padding(
      padding: EdgeInsets.all(pad),
      child: ConstrainedBox(
        constraints: BoxConstraints(minHeight: small ? 150 : 190),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Container(
                  width: small ? 46 : 64,
                  height: small ? 46 : 64,
                  decoration: BoxDecoration(
                    color: idle ? a.color.withValues(alpha: 0.12) : Colors.white.withValues(alpha: 0.2),
                    borderRadius: BorderRadius.circular(18),
                  ),
                  child: Icon(e.icon, size: small ? 28 : 40, color: idle ? a.color : Colors.white),
                ),
                const Spacer(),
                if (n != null && n > 0)
                  Badge.count(
                    key: Key('${e.label}.badge'),
                    count: n,
                    maxCount: 99999, // the real number (Dielňa: 1600 rows to put away), not "999+"
                    backgroundColor: Colors.white,
                    textColor: a.color,
                  ),
              ],
            ),
            const Spacer(),
            Text(t(e.label), maxLines: 2, overflow: TextOverflow.ellipsis, style: titleStyle),
            SizedBox(height: small ? 2 : 4),
            Text(
              sub,
              maxLines: 2,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(
                fontSize: small ? 14 : 16,
                fontWeight: FontWeight.w600,
                color: idle ? cs.onSurfaceVariant : Colors.white.withValues(alpha: 0.85),
              ),
            ),
          ],
        ),
      ),
    );
    return Card(
      key: Key(e.label),
      color: idle ? a.container : a.color,
      elevation: idle ? 0 : 3,
      shadowColor: a.color.withValues(alpha: 0.5),
      child: InkWell(
        onTap: () => _open(e),
        splashColor: (idle ? a.color : Colors.white).withValues(alpha: 0.2),
        child: content,
      ),
    );
  }
}
