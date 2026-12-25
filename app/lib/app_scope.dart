import 'package:flutter/material.dart';

import 'api.dart';
import 'scan.dart';
import 'session.dart';
import 'strings.dart';
import 'ui_log.dart';

/// Session and texts for every screen: App.of(context).
class App extends InheritedNotifier<Session> {
  const App({super.key, required Session session, required this.t, required this.scanner, required super.child})
      : super(notifier: session);

  final T t;
  final ScanHub scanner;

  Session get session => notifier!;

  static App of(BuildContext context) => context.dependOnInheritedWidgetOfExactType<App>()!;
}

/// Text of an error for the person on the floor. The server's own message is more exact (it names the place, the
/// quantity …); it is used when the server wrote it in the language of the app, otherwise the translation of the
/// error code is shown.
String errorText(T t, Object e) {
  final text = errorMessage(t, e);
  uiLog.error(text, e is ApiException ? e.code : null); // every error the person sees, in the record of the app use
  return text;
}

/// [errorText] without the record, for a widget being built (the record looks the screen up in the tree).
String errorMessage(T t, Object e) {
  if (e is ApiException) {
    if (e.code == 'insecure_http') return t('err.insecure_http');
    if (e.code == 'offline_code') return t('err.offline_code');
    if (e.isNetwork || (e.isUnanswered && e.code.startsWith('http_'))) return t('err.network'); // proxy 502/504
    final key = 'err.${e.code}';
    const always = {'bad_login', 'invalid_token', 'internal', 'invalid_request'};   // no useful detail from the server
    final known = t.has(key);
    final ownLanguage = e.message.isNotEmpty && (e.lang ?? T.legacyServerLanguage) == t.lang;
    if (known && (always.contains(e.code) || !ownLanguage)) return t(key);
    // a code newer than this app: never show a text in another language than the person works in
    if (ownLanguage) return e.message;
    return t('err.unknown_code', {'code': e.code});
  }
  return '$e';
}

/// Runs a call with the session token; an expired session sends the person back to the login screen.
Future<R> withSession<R>(BuildContext context, Future<R> Function(Session s) call) async {
  final s = App.of(context).session;
  s.touch();
  try {
    return await call(s);
  } on ApiException catch (e) {
    if (e.isLoggedOut) await s.sessionExpired();
    rethrow;
  }
}
