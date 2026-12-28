import 'dart:async';

import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/kept_docs.dart';
import 'package:stowmesh_scanner/ui_log.dart';

/// Every widget test runs on a phone-wide screen (412 dp, the width the screens are designed for), so a too wide
/// layout fails the test; the screen is taller than a phone, so the tests need not scroll to what they check.
Future<void> testExecutable(FutureOr<void> Function() testMain) async {
  setUp(() {
    final view = TestWidgetsFlutterBinding.ensureInitialized().platformDispatcher.implicitView!;
    view.physicalSize = const Size(412 * 3, 1600 * 3);
    view.devicePixelRatio = 3;
    // the documents kept on the device stay in the memory of the test (a real file never completes under the fake
    // clock of a widget test and would outlive the test); each test starts without any
    keptDocsDir = () async => throw UnsupportedError('widget tests keep the documents in memory');
    KeptDocs.memory.clear();
    // a test drops the app without closing its pages: the log of the screen would keep them all (12 GB in a simulator)
    uiLog.observer.stack.clear();
    // every text field asks the system for its text actions; without an answer the test binding keeps the question,
    // and with it the whole screen, until the process ends
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(SystemChannels.processText, (_) async => null);
  });
  await testMain();
}
