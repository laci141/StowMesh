import 'dart:ui';

import 'package:flutter/gestures.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_localizations/flutter_localizations.dart';

import 'api.dart' show apiLanguage;
import 'app_scope.dart';
import 'file_store.dart';
import 'scan.dart';
import 'screens/connect.dart';
import 'screens/home.dart';
import 'screens/login.dart';
import 'session.dart';
import 'sound.dart';
import 'strings.dart';
import 'theme/stow_theme.dart';
import 'ui_log.dart';
import 'widgets/work_steps.dart' show clearNotHere;

/// Enter and space of the keypad belong to the work screen (its main button, see ScanListener.onKey), never to
/// whatever button happens to have the focus: a held Enter once sent "Later" 60 times in 40 s (pilot 11.12.2026).
final padShortcuts = <ShortcutActivator, Intent>{
  ...WidgetsApp.defaultShortcuts,
  const SingleActivator(LogicalKeyboardKey.enter): const DoNothingAndStopPropagationIntent(),
  const SingleActivator(LogicalKeyboardKey.numpadEnter): const DoNothingAndStopPropagationIntent(),
  const SingleActivator(LogicalKeyboardKey.space): const DoNothingAndStopPropagationIntent(),
};

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  final store = FileStore(SecureStore());
  await uiLog.open(store);
  // faults of the app go to the record of the app use (our own server, nothing to third parties)
  final shown = FlutterError.onError;
  FlutterError.onError = (d) {
    uiLog.crash(d.exception, d.stack, d.context?.toDescription());
    shown?.call(d);
  };
  PlatformDispatcher.instance.onError = (e, s) {
    uiLog.crash(e, s, 'async');
    return false;
  };
  Sounds.useDevice();
  final session = Session(store);
  final scanner = ScanHub();
  runApp(StowmeshApp(session: session, scanner: scanner));
  uiLog.attach();
  scanner.start();
  session.start();
}

class StowmeshApp extends StatefulWidget {
  const StowmeshApp({super.key, required this.session, required this.scanner});

  final Session session;
  final ScanHub scanner;

  @override
  State<StowmeshApp> createState() => _StowmeshAppState();
}

class _StowmeshAppState extends State<StowmeshApp> with WidgetsBindingObserver {
  final _nav = GlobalKey<NavigatorState>();
  final _messenger = GlobalKey<ScaffoldMessengerState>();
  late final _snackOff = _ClearSnacksOnPage(() {
    _messenger.currentState?.clearSnackBars();
    clearNotHere();
  });
  late Stage _stage; // set in initState: a lazy first read in _stageChanged would already see the new stage

  Session get session => widget.session;

  @override
  void initState() {
    super.initState();
    _stage = session.stage;
    // upright only: a reader tilted in the hand turned the quantity step sideways, where it does not fit (review v16 A8)
    SystemChrome.setPreferredOrientations([DeviceOrientation.portraitUp]);
    session.addListener(_stageChanged);
    WidgetsBinding.instance.addObserver(this);
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    session.removeListener(_stageChanged);
    super.dispose();
  }

  /// Back in the app: what the person may do could have changed on the server (new version, new role).
  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) session.refresh();
  }

  /// Logout, expired session or disconnect: close all open screens.
  void _stageChanged() {
    if (session.stage != _stage) {
      _stage = session.stage;
      _nav.currentState?.popUntil((r) => r.isFirst);
      uiLog.screenChanged('stage'); // the home page itself changed (connect, login, menu)
    }
  }

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: session,
      builder: (context, _) {
        final lang = session.lang ?? WidgetsBinding.instance.platformDispatcher.locale.languageCode;
        final t = T(lang);
        apiLanguage = t.lang; // the server writes its messages in the language of the app when it can
        return App(
          session: session,
          t: t,
          scanner: widget.scanner,
          child: MaterialApp(
            navigatorKey: _nav,
            scaffoldMessengerKey: _messenger,
            navigatorObservers: [uiLog.observer, _snackOff],
            shortcuts: padShortcuts,
            title: 'Stowmesh',
            debugShowCheckedModeBanner: false,
            locale: Locale(t.lang), // dialogs, date picker, text direction in the same language as the app
            supportedLocales: [for (final c in T.codes) Locale(c)],
            localizationsDelegates: GlobalMaterialLocalizations.delegates,
            theme: StowTheme.light(),
            darkTheme: StowTheme.dark(),
            themeMode: ThemeMode.light, // the light theme has the highest contrast under warehouse lamps
            // Zebra: smaller big type, and the device font size counts at most ×1.15 (Android "Large") — the work
            // texts are big already; at "Largest" the item would drop off the pick screen.
            builder: (context, child) => uiLog.wrap(
              // A tap may slide as far as on other platforms (18 dp), not only the Android slop (Zebra: 8 dp):
              // a glove or a thumb slid 8–19 dp and the tile or Back did nothing (pilot 16.12.: 5 taps on
              // "Picking", 2 on Back in the record without effect, the one with less than 8 dp worked).
              MediaQuery(
                data: MediaQuery.of(context).copyWith(gestureSettings: const DeviceGestureSettings(touchSlop: kTouchSlop)),
                child: MediaQuery.sizeOf(context).width < 380
                    ? MediaQuery.withClampedTextScaling(
                        maxScaleFactor: 1.15,
                        child: Theme(data: StowTheme.compact(Theme.of(context)), child: child!),
                      )
                    : child!,
              ),
            ),
            home: switch (session.stage) {
              Stage.starting => const Scaffold(body: Center(child: CircularProgressIndicator())),
              Stage.disconnected => const ConnectScreen(),
              Stage.loggedOut => const LoginScreen(),
              Stage.loggedIn => const HomeScreen(),
            },
          ),
        );
      },
    );
  }
}

/// A warning of the list ("a parcel label — tap the order first") goes away with the list: left on the next screen,
/// on the Zebra it covered "+" and the buttons of the order, and taps there did nothing (field tests #65, #70).
class _ClearSnacksOnPage extends NavigatorObserver {
  _ClearSnacksOnPage(this.clear);

  final void Function() clear;

  @override
  void didPush(Route<dynamic> route, Route<dynamic>? previousRoute) {
    if (route is PageRoute) clear();
  }

  @override
  void didPop(Route<dynamic> route, Route<dynamic>? previousRoute) {
    if (route is PageRoute) clear();
  }
}
