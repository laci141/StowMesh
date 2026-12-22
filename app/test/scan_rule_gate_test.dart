import 'dart:io';

import 'package:flutter_test/flutter_test.dart';

/// Review v19 H1: what a scanned code is, is decided by one rule on the server (GET /v1/scan, code_kind.dart). A screen
/// does not guess it from the shape of a tag or by its own /v1/items and /v1/locations — a new kind of code (a sticker
/// of another system, an SSCC, a QR with a URL) is then taught in one place, not again screen by screen.
void main() {
  // the only places allowed to do it, and why
  const allowed = {
    'lib/tag_shape.dart': 'the shape itself',
    'lib/code_kind.dart': 'the same answer for a server without /v1/scan',
    'lib/session.dart': 'the patterns of the warehouse for the shape',
    'lib/screens/issue.dart': 'a draft kept before the kind was kept',
    'lib/screens/loans.dart': 'a loan of a server that does not say the kind of its place',
    'lib/screens/info.dart': 'the info screen shows everything about a code, not a step of work',
    'lib/screens/tag_store.dart': 'returned tags of another system, with the correction of a typed code',
  };
  final guess = RegExp(r"tagRe\.hasMatch|'/v1/items',\s*\{'code'|'/v1/locations',\s*\{'code'");

  test('no screen decides by itself what a scanned code is', () {
    final found = <String>[];
    for (final f in Directory('lib').listSync(recursive: true).whereType<File>()) {
      final path = f.path.replaceAll(r'\', '/');
      if (!path.endsWith('.dart') || allowed.containsKey(path)) continue;
      final lines = f.readAsLinesSync();
      for (var i = 0; i < lines.length; i++) {
        if (guess.hasMatch(lines[i])) found.add('$path:${i + 1}: ${lines[i].trim()}');
      }
    }
    expect(found, isEmpty, reason: 'ask scanCode (code_kind.dart) instead:\n${found.join('\n')}');
  });
}
