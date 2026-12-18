import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/scan.dart';

import 'fake_server.dart';
import 'review_helpers.dart';
import 'zebra_screen.dart';

const _sscc = '358000000000000100';

/// Parcel check on the reader (V-C1, Peter 18.12.): the picker checks his own parcel blind, or does a check the
/// office gave; the server says what is missing, extra or of another count. Nothing in the stock changes.
void main() {
  setUpAll(loadRealFonts);

  FakeServer warehouse() => FakeServer()
    ..userCommands = ['pick', 'finish_parcel_check']
    ..parcels[_sscc] = {'parcel_id': 7, 'sscc': _sscc, 'status': 'closed', 'content': []}
    ..parcelStock[7] = {40: 3};

  testWidgets('own check, items only: blind (the content is not shown), an unknown code said, clean = green',
      (tester) async {
    final server = warehouse();
    final (_, hub) = await openTile(tester, server, 'menu.pcheck');
    expect(find.byKey(const Key('pcheck.mode')), findsOneWidget);
    await scan(tester, hub, '00$_sscc');
    expect(find.byKey(const Key('pcheck.sscc')), findsOneWidget);
    expect(find.text('BRZ-100'), findsNothing, reason: 'the content of the parcel is not shown before the result');
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, '8580000000001');
    expect(find.byKey(const Key('pcheck.line.40')), findsOneWidget);
    expect(find.text('Naskenované artikle: 1'), findsOneWidget, reason: 'items only: each item once');
    await tester.tap(find.byKey(const Key('pcheck.finish')));
    await tester.pumpAndSettle();
    final sent = server.sent('finish_parcel_check').single;
    expect(sent['parcel_id'], 7);
    expect(sent['mode'], 'items');
    expect(sent['counts'], [{'item_id': 40, 'qty': '1'}]);
    expect(sent.containsKey('check_id'), isFalse);
    expect(find.byKey(const Key('pcheck.clean')), findsOneWidget);
  });

  testWidgets('own check with pieces: the count differs and an extra item — orange, blocked said', (tester) async {
    final server = warehouse()..parcelCheckBlock = true;
    final (_, hub) = await openTile(tester, server, 'menu.pcheck');
    await tester.tap(find.text('S počtom kusov'));
    await tester.pumpAndSettle();
    await scan(tester, hub, _sscc);
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, '8580000000001');
    await scan(tester, hub, '8580000000099');
    await scan(tester, hub, 'NIC-TAKE');
    expect(find.text('2 ks'), findsOneWidget);
    expect(find.byKey(const Key('pcheck.unknown')), findsOneWidget);
    await tester.tap(find.byKey(const Key('pcheck.finish')));
    await tester.pumpAndSettle();
    final sent = server.sent('finish_parcel_check').single;
    expect(sent['mode'], 'qty');
    expect(sent['codes'], ['NIC-TAKE']);
    expect(find.byKey(const Key('pcheck.diff')), findsOneWidget);
    expect(find.textContaining('nedá sa zabaliť ani odoslať'), findsWidgets);
    await tester.scrollUntilVisible(find.byKey(const Key('pcheck.ok_items')), 100,
        scrollable: find.descendant(of: find.byKey(const Key('pcheck.list')), matching: find.byType(Scrollable)));
    expect(find.byKey(const Key('pcheck.count')), findsOneWidget);
    expect(find.byKey(const Key('pcheck.extra')), findsOneWidget);
    expect(find.byKey(const Key('pcheck.unknown')), findsOneWidget);
  });

  testWidgets('a check given by the office: listed, scanning its label takes it (mode and id), another label refused',
      (tester) async {
    final server = warehouse()
      ..parcelChecks.add({
        'check_id': 31, 'parcel_id': 7, 'sscc': _sscc, 'mode': 'qty', 'note': 'reklamácia', 'created_name': 'Kancelária',
        'mine': true, 'erp_doc_no': 'VY-1', 'customer': 'Moto Baláž',
      });
    final (_, hub) = await openTile(tester, server, 'menu.pcheck');
    expect(find.byKey(const Key('pcheck.given.31')), findsOneWidget);
    await scan(tester, hub, _sscc);
    expect(find.byKey(const Key('pcheck.mode_text')), findsOneWidget);
    expect(find.textContaining('S počtom kusov'), findsOneWidget);
    await scan(tester, hub, '358000000000000200');
    expect(find.textContaining('je iný balík'), findsOneWidget);
    for (var i = 0; i < 3; i++) {
      await scan(tester, hub, '8580000000001');
    }
    await tester.tap(find.byKey(const Key('pcheck.finish')));
    await tester.pumpAndSettle();
    final sent = server.sent('finish_parcel_check').single;
    expect(sent['check_id'], 31);
    expect(sent['counts'], [{'item_id': 40, 'qty': '3'}]);
    expect(find.byKey(const Key('pcheck.clean')), findsOneWidget);
    await tester.tap(find.byKey(const Key('pcheck.next')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('pcheck.given.31')), findsNothing, reason: 'done checks leave the list');
  });

  testWidgets('phone without a scanner: the big SKENOVAŤ with words, Vyhodnotiť under it (Peter 18.12.)',
      (tester) async {
    final server = warehouse();
    final (_, hub) = await openTile(tester, server, 'menu.pcheck');
    hub.add(const Scan(_sscc, ScanSource.camera));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('pcheck.sscc')), findsOneWidget);
    final big = find.byKey(const Key('scan.big'));
    expect(find.descendant(of: big, matching: find.text('SKENOVAŤ')), findsOneWidget);
    final finish = find.byKey(const Key('pcheck.finish'));
    expect(tester.getRect(big).bottom, lessThanOrEqualTo(tester.getRect(finish).top));
    expect(tester.getSize(big).width, tester.getSize(finish).width, reason: 'full width, not a square');
  });

  testWidgets('a shipped parcel cannot be checked', (tester) async {
    final server = warehouse();
    server.parcels[_sscc] = {'parcel_id': 7, 'sscc': _sscc, 'status': 'shipped', 'content': []};
    final (_, hub) = await openTile(tester, server, 'menu.pcheck');
    await scan(tester, hub, _sscc);
    expect(find.byKey(const Key('pcheck.sscc')), findsNothing);
    expect(find.textContaining('už nie je v sklade'), findsOneWidget);
  });
}
