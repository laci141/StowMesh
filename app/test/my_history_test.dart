import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'fake_server.dart';
import 'review_helpers.dart';
import 'zebra_screen.dart';

const _sscc = '358000000000000100';

/// My history today (Peter 18.12.): what I did since midnight, the newest first, only to look at; from a closed
/// parcel straight into its check.
void main() {
  setUpAll(loadRealFonts);

  FakeServer warehouse() => FakeServer()
    ..userCommands = ['pick', 'finish_parcel_check']
    ..parcels[_sscc] = {'parcel_id': 7, 'sscc': _sscc, 'status': 'closed', 'content': []}
    ..parcelStock[7] = {40: 3}
    ..history.addAll([
      {
        'type': 'signal', 'id': 5, 'at': '2026-12-18T09:40:00+00:00', 'kind': 'not_found', 'item_id': 41,
        'sku': 'FLT-200', 'item_name': 'Olejový filter', 'uom': 'ks', 'location_code': 'A-01-03', 'place_code': 'A-01-03',
      },
      {
        'type': 'parcel', 'id': 9, 'at': '2026-12-18T09:31:00+00:00', 'parcel_id': 7, 'sscc': _sscc,
        'parcel_status': 'closed', 'doc_no': 'PD-0001',
        'goods': [
          {'item_id': 40, 'sku': 'BRZ-100', 'item_name': 'Brzdové platničky', 'uom': 'ks', 'qty': '3.000'},
        ],
      },
      {
        'type': 'move', 'id': 77, 'at': '2026-12-18T09:30:00+00:00', 'kind': 'pick', 'item_id': 40, 'sku': 'BRZ-100',
        'item_name': 'Brzdové platničky', 'uom': 'ks', 'qty': '3.000', 'from_place_code': 'A-01-02',
        'from_location_code': 'A-01-02', 'to_place_code': null, 'to_location_code': null, 'doc_no': 'PD-0001',
        'sscc': _sscc, 'reason_code': null,
      },
    ]);

  testWidgets('read only, the newest first: Not found, the closed parcel with its goods, the picked pieces',
      (tester) async {
    final server = warehouse();
    final (_, hub) = await openTile(tester, server, 'menu.history');
    expect(server.lastHistoryQuery?['since'], isNotNull, reason: 'today = since the midnight on the reader');
    expect(find.text('Moja história dnes'), findsOneWidget);
    final signal = tester.getTopLeft(find.byKey(const Key('hist.signal.5'))).dy;
    final parcel = tester.getTopLeft(find.byKey(const Key('hist.parcel.$_sscc'))).dy;
    final pick = tester.getTopLeft(find.byKey(const Key('hist.move.77'))).dy;
    expect(signal < parcel && parcel < pick, isTrue);
    expect(find.text('Nenašiel som'), findsOneWidget);
    expect(find.text('Uzavretý balík …0100'), findsOneWidget);
    expect(find.text('BRZ-100  3 ks'), findsOneWidget);
    expect(find.text('Vychystané'), findsOneWidget);
    expect(find.text('3 ks · A-01-02 · PD-0001 · Balík …0100'), findsOneWidget);
    await scan(tester, hub, '8580000000001');
    expect(find.byKey(const Key('scan.not_here')), findsOneWidget, reason: 'a scan here is said, nothing happens');
    expect(server.sent('finish_parcel_check'), isEmpty);
  });

  testWidgets('Check the parcel from the history: the check starts on that parcel at once', (tester) async {
    final server = warehouse();
    final (_, hub) = await openTile(tester, server, 'menu.history');
    await tester.tap(find.byKey(const Key('hist.check.$_sscc')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('pcheck.sscc')), findsOneWidget);
    await scan(tester, hub, '8580000000001');
    await tester.tap(find.byKey(const Key('pcheck.finish')));
    await tester.pumpAndSettle();
    expect(server.sent('finish_parcel_check').single['parcel_id'], 7);
    expect(find.byKey(const Key('pcheck.clean')), findsOneWidget);
  });

  testWidgets('nothing done yet today: said so; no check button without the right', (tester) async {
    final server = FakeServer()..userCommands = ['pick'];
    await openTile(tester, server, 'menu.history');
    expect(find.byKey(const Key('hist.empty')), findsOneWidget);
    expect(find.text('Dnes si ešte nič neurobil'), findsOneWidget);
  });
}
