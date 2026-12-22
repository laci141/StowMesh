import 'dart:async';
import 'dart:ui';

import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/kept_docs.dart';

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
  });
  await testMain();
}
