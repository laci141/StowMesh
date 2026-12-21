import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/new_goods.dart';

import 'fake_server.dart';
import 'sim_operator.dart';
import 'zebra_screen.dart';

const _barcode = '4006381333931';
final _jpeg = Uint8List.fromList([0xff, 0xd8, 0xff, 0xe0, ...List.filled(40, 1)]);

/// Systematic flow of new goods ([flowMatrix]): every action in every state. Photos and codes are collected on the
/// reader and saved in one step, so "nothing started is lost" means: they are not dropped by Back or ESC without
/// asking, and the row is saved into the queue once — with the barcode and a photo.
class _Worker extends Operator {
  _Worker(super.tester, super.server, super.hub, super.seed);

  bool collectedBefore = false;

  bool get onScreen => find.byType(NewGoodsScreen).evaluate().isNotEmpty;

  /// The screen is taller than the Zebra: what is scrolled away still counts (the person scrolls to it).
  Finder _key(String key) => find.byKey(Key(key), skipOffstage: false);

  @override
  bool has(String key) => _key(key).evaluate().isNotEmpty;

  @override
  bool enabled(String key) {
    final f = _key(key);
    if (f.evaluate().isEmpty) return false;
    final w = tester.widget(f.first);
    return w is! ButtonStyleButton || w.onPressed != null;
  }

  bool get hasPhoto => has('ng.photo.0');
  String? get barcode {
    final f = _key('ng.barcode');
    return f.evaluate().isEmpty ? null : tester.widget<Text>(f.first).data;
  }

  bool get collected => onScreen && (hasPhoto || barcode == _barcode);
  Set<String> get saved => written('capture_new_goods', 0);

  @override
  Future<void> tap(String key) async {
    final f = _key(key);
    if (!enabled(key)) return;
    await tester.ensureVisible(f.first);
    await tester.pumpAndSettle();
    log.add('tap $key');
    await tester.tap(f.first, warnIfMissed: false);
    await settle();
  }

  /// After the action: what was collected is gone only by its own ✕, by saving, or after a question.
  void checkKept() {
    final removed = log.any((l) => l.startsWith('--- Remove') || l.startsWith('--- Clear') ||
        l.startsWith('--- scan another') || l.startsWith('--- answer yes'));
    if (collectedBefore && !collected && saved.isEmpty && !removed && !has('ask.yes')) {
      violation = 'the photo and the barcode were dropped without asking';
    }
  }

  Future<bool> finish() async {
    for (var i = 0; i < 30; i++) {
      if (has('ask.no')) {
        await tap('ask.no'); // stay: the work is not thrown away
      } else if (has('work.retry')) {
        await tap('work.retry');
      } else if (saved.isNotEmpty) {
        return true;
      } else if (!onScreen) {
        await tap('menu.new_goods');
      } else if (!hasPhoto) {
        await tap('ng.take');
      } else if (barcode != _barcode) {
        await scan(_barcode);
      } else {
        await tap('ng.save');
      }
    }
    return false;
  }

  void checkWritten() {
    expect(saved, hasLength(1), reason: 'saved ${saved.length}×\n$report');
    final c = server.commands.firstWhere((c) => saved.contains(c['step_id']));
    expect(c['barcode'], anyOf(_barcode, isNull), reason: report); // a photo alone is a row too
    expect(c['photos'] as List, isNotEmpty, reason: report);
  }
}

Future<_Worker> _open(WidgetTester tester) async {
  takeGoodsPhoto = ({required bool gallery}) async => _jpeg;
  final server = FakeServer()..userCommands = ['capture_new_goods'];
  final session = newSession(server);
  final hub = ScanHub();
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
  await tester.pumpAndSettle();
  await tester.ensureVisible(find.byKey(const Key('menu.new_goods')));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('menu.new_goods')));
  await tester.pumpAndSettle();
  hub.startKeyboard();
  addTearDown(hub.dispose);
  return _Worker(tester, server, hub, 0);
}

void main() {
  final env = SimEnv(const []);
  if (env.zebra) setUpAll(loadRealFonts);
  Future<bool> tapIf(_Worker o, String key) async {
    if (!o.enabled(key) || (o.has('ask.yes') && !key.startsWith('ask.'))) return false; // covered by the question
    await o.tap(key);
    return true;
  }

  Future<bool> scanIf(_Worker o, String code) async {
    if (!o.onScreen) return false;
    await o.scan(code);
    return true;
  }

  flowMatrix<_Worker>(
    flow: 'new goods',
    zebra: env.zebra,
    states: const ['empty', 'photo', 'barcode', 'filled', 'question'],
    actions: {
      ...Operator.commonFlowActions('/v1/new-goods'),
      ...Operator.codeMatrix(),
      'Save': (o) => tapIf(o, 'ng.save'),
      'Take a photo': (o) => tapIf(o, 'ng.take'),
      'Remove the photo': (o) => tapIf(o, 'ng.photo.0.remove'),
      'Clear the barcode': (o) => tapIf(o, 'ng.barcode.clear'),
      'hold Enter': (o) async {
        await o.enter(hold: true);
        return true;
      },
      'answer yes': (o) => tapIf(o, 'ask.yes'),
      'answer no': (o) => tapIf(o, 'ask.no'),
      'scan while asked': (o) async {
        if (!o.has('ask.yes')) return false;
        await o.scanWhileModal('B-05-01', 'the question');
        return true;
      },
      'scan the barcode again': (o) => scanIf(o, _barcode),
      'scan another barcode': (o) => scanIf(o, '5901234123457'),
      'scan a known item': (o) => scanIf(o, '8580000000001'),
      'scan a tag': (o) => scanIf(o, 'TG0000000026'),
      'scan a place': (o) => scanIf(o, 'B-05-01'),
      'scan a web link': (o) => scanIf(o, 'https://example.com/x'),
    },
    start: _open,
    reach: (o, state) async {
      bool reached() {
        o.collectedBefore = o.collected || o.has('ask.yes');
        return switch (state) {
          'empty' => o.onScreen && !o.collected,
          'photo' => o.hasPhoto,
          'barcode' => o.barcode == _barcode,
          'question' => o.has('ask.yes'),
          _ => o.collected,
        };
      }

      if (state == 'empty') return reached();
      await o.tap('ng.take');
      if (state == 'photo') return reached();
      await o.scan(_barcode);
      if (state == 'barcode') return reached();
      if (state == 'question') {
        await o.back();
        return reached();
      }
      await o.scan('TG0000000026');
      await o.scan('B-05-01');
      await o.type('3');
      return reached();
    },
    checkMove: (o, _) => o.checkKept(),
    finish: (o) => o.finish(),
    checkWritten: (o) => o.checkWritten(),
  );
}
