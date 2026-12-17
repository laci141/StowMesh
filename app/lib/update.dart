import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:path_provider/path_provider.dart';

import 'api.dart';
import 'app_scope.dart';
import 'session.dart';
import 'theme/stow_theme.dart';
import 'version.dart';

/// Is [offered] (e.g. 0.1.0+10) newer than [current]? Numbers compared in order: major, minor, patch, build.
bool isNewerVersion(String offered, String current) {
  List<int> parts(String v) => [for (final m in RegExp(r'\d+').allMatches(v)) int.parse(m[0]!)];
  final a = parts(offered), b = parts(current);
  for (var i = 0; i < a.length || i < b.length; i++) {
    final x = i < a.length ? a[i] : 0, y = i < b.length ? b[i] : 0;
    if (x != y) return x > y;
  }
  return false;
}

/// Hands the downloaded APK to the system installer (MainActivity.installApk): "permission" (the person must allow
/// installing from Stowmesh first), "bad_hash", "aborted", "failed: …"; a finished install restarts the app.
/// Tests replace both.
Future<String> Function(String path, String sha256) installApk = (path, sha256) async =>
    await const MethodChannel('org.stowmesh.scanner/device')
        .invokeMethod<String>('installApk', {'path': path, 'sha256': sha256}) ??
    'failed';
Future<Directory> Function() updateDir = getTemporaryDirectory;

/// May Stowmesh install apps ("Install unknown apps")? With [ask] a missing permission also opens its system
/// setting. Asked before the download, so the 70 MB are not fetched only to be refused (pilot 16.12.).
Future<bool> Function({bool ask}) installAllowed = ({bool ask = false}) async {
  try {
    return await const MethodChannel('org.stowmesh.scanner/device').invokeMethod<bool>('installAllowed', {'ask': ask}) ??
        true;
  } catch (_) {
    return true; // no Android side (desktop, tests)
  }
};

/// While the update downloads and waits for the install, Android keeps the app alive (MainActivity → UpdateService)
/// and shows [text] with [pct] in the notification bar, so switching to another app does not cut the download
/// (pilot 16.12.). [text] null ends it. [pct] 0..100, -1 = size unknown, -2 = downloaded.
Future<void> Function(String? text, int pct) updateNotice = (text, pct) async {
  try {
    await const MethodChannel('org.stowmesh.scanner/device').invokeMethod('updateNotice', {'text': text, 'pct': pct});
  } catch (_) {
    // no Android side (desktop, tests): the download runs the same, only without the guard
  }
};

/// Band on the login and home screens when the server offers a newer app: one tap downloads it and opens the
/// system installer — no browser, no typing an address (pilot 16.12.: a worker typed the APK address into the
/// Google search box). Shows nothing when the server offers no update or this version is the newest.
class UpdateBanner extends StatefulWidget {
  const UpdateBanner({super.key});

  @override
  State<UpdateBanner> createState() => UpdateBannerState();
}

class UpdateBannerState extends State<UpdateBanner> with WidgetsBindingObserver {
  Map<String, dynamic>? _offer;
  bool _checked = false;
  DateTime _lastCheck = DateTime.fromMillisecondsSinceEpoch(0);
  double? _progress; // downloading: 0..1, or -1 while the size is unknown
  String? _state; // confirm, permission, bad_hash, failed
  String _detail = '';

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this); // a return from the system settings is heard
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  /// Back from the "Install unknown apps" setting: once allowed, the update goes on by itself — no second tap.
  /// Back from a screen off or another app: asks the server again (pilot 17.12.: a running app offered the new
  /// version only after it was closed and opened), at most once a minute.
  @override
  Future<void> didChangeAppLifecycleState(AppLifecycleState state) async {
    if (state != AppLifecycleState.resumed || _progress != null) return;
    if (_state == 'permission') {
      if (await installAllowed() && mounted && _state == 'permission') _update();
    } else if (_offer == null && DateTime.now().difference(_lastCheck) > const Duration(minutes: 1) && mounted) {
      check();
    }
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (!_checked) {
      _checked = true;
      _check(App.of(context).session);
    }
  }

  /// Asks the server for a newer app (also "Check for updates" in the ⋮ menu): true = offered (the band shows),
  /// false = this is the newest, null = could not ask (no network, older server).
  Future<bool?> check() => _check(App.of(context).session);

  Future<bool?> _check(Session s) async {
    final api = s.api, token = s.anyToken;
    if (api == null || token == null) return null;
    _lastCheck = DateTime.now();
    try {
      final r = await api.get('/v1/app/latest', token: token);
      final v = r['version'];
      final newer = v is String && isNewerVersion(v, appVersion);
      if (mounted && newer) setState(() => _offer = r);
      return newer;
    } catch (_) {
      return null; // an older server or no network: no offer
    }
  }

  Future<void> _update() async {
    final app = App.of(context);
    final s = app.session;
    final api = s.api, token = s.anyToken, offer = _offer;
    if (api == null || token == null || offer == null) return;
    setState(() {
      _progress = -1;
      _state = null;
    });
    String answer;
    var shown = -3;
    void notice(int pct) {
      if (pct == shown) return; // the bar moves by whole percent, not on every received block
      shown = pct;
      updateNotice(
          pct == -2 ? app.t('update.tap_install') : app.t('update.downloading', {'pct': pct < 0 ? '…' : '$pct %'}),
          pct);
    }

    final sha = offer['sha256'] as String;
    final dir = await updateDir();
    final file = File('${dir.path}/stowmesh-update.apk');
    // written only after a whole download: the same offer again (e.g. after allowing installs) skips the 70 MB
    final done = File('${dir.path}/stowmesh-update.sha256');
    if (!await installAllowed(ask: true)) {
      if (mounted) {
        setState(() {
          _progress = null;
          _state = 'permission';
        });
      }
      return;
    }
    try {
      if (!(await done.exists() && await file.exists() && (await done.readAsString()) == sha)) {
        if (await done.exists()) await done.delete();
        notice(-1);
        await api.download('/v1/app/apk', token: token, to: file, onProgress: (got, total) {
          if (mounted) setState(() => _progress = total > 0 ? got / total : -1);
          notice(total > 0 ? got * 100 ~/ total : -1);
        });
        await done.writeAsString(sha);
      }
      if (mounted) setState(() => _state = 'confirm');
      notice(-2);
      answer = await installApk(file.path, sha);
      if (answer == 'bad_hash' && await done.exists()) await done.delete(); // the next tap fetches it anew
    } catch (e) {
      answer = 'failed: ${e is ApiException ? (e.isNetwork ? app.t('err.network') : e.message) : e}';
    } finally {
      updateNotice(null, 0);
    }
    if (!mounted) return;
    setState(() {
      _progress = null;
      _state = answer == 'aborted' || answer == 'installed' ? null : answer.split(':').first;
      _detail = answer.contains(':') ? answer.substring(answer.indexOf(':') + 1).trim() : '';
    });
  }

  @override
  Widget build(BuildContext context) {
    final offer = _offer;
    final s = App.of(context).session;
    if (offer == null || s.unsent != null) return const SizedBox.shrink(); // a kept step is sent first
    final t = App.of(context).t;
    final c = context.stowColors;
    final cs = Theme.of(context).colorScheme;
    final busy = _progress != null;
    final problem = _state == 'permission' || _state == 'bad_hash' || _state == 'failed';
    final fg = problem ? c.onWarnContainer : cs.onPrimaryContainer;
    final text = switch (_state) {
      'confirm' => t('update.confirm'),
      'permission' => t('update.permission'),
      'bad_hash' => t('update.bad_hash'),
      'failed' => t('update.failed', {'error': _detail}),
      _ when busy => t('update.downloading', {'pct': _progress! < 0 ? '…' : '${(_progress! * 100).round()} %'}),
      _ => t('update.available', {'version': offer['version'] as String}),
    };
    return Material(
      key: const Key('update.banner'),
      color: problem ? c.warnContainer : cs.primaryContainer,
      child: Padding(
        padding: const EdgeInsets.fromLTRB(16, 10, 16, 10),
        child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Row(children: [
            Icon(problem ? Icons.warning : Icons.system_update, size: 30, color: fg),
            const SizedBox(width: 12),
            Expanded(
              child: Text(text,
                  key: const Key('update.text'),
                  style: TextStyle(fontSize: 17, fontWeight: FontWeight.w800, color: fg)),
            ),
          ]),
          if (busy && _state != 'confirm') ...[
            const SizedBox(height: 8),
            LinearProgressIndicator(value: _progress! < 0 ? null : _progress),
          ],
          const SizedBox(height: 8),
          FilledButton.icon(
            key: const Key('update.button'),
            onPressed: busy ? null : _update,
            icon: const Icon(Icons.download),
            label: Text(t('update.button').toUpperCase()),
          ),
        ]),
      ),
    );
  }
}
