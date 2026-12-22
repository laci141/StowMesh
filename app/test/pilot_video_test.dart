import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:stowmesh_scanner/widgets/scan_bar.dart' show PadAnswer;
import 'package:stowmesh_scanner/widgets/stow_ui.dart';

import 'fake_server.dart';
import 'operator_mistakes_test.dart' show message, open;
import 'pick_test.dart' show scan;

/// Findings from the pilot videos on the Zebra (11. 12. 2026, documents CV261211-005/-006).

/// Brake pads at A-01-02 (task 7), filters at B-05-01 (task 8), both in VY-001.
FakeServer twoRows() => FakeServer()
  ..askAfterPick = null
  ..pickRows = [
    {
      'task_id': 7, 'order_id': 3, 'erp_doc_no': 'VY-001', 'item_id': 40, 'sku': 'BRZ-100',
      'item_name': 'Brzdové platničky', 'uom': 'ks', 'location_id': 101, 'place_code': 'A-01-02',
      'location_code': 'A-01-02', 'qty_to_pick': '2.000', 'later_at': null,
    },
    {
      'task_id': 8, 'order_id': 3, 'erp_doc_no': 'VY-001', 'item_id': 41, 'sku': 'FIL-200',
      'item_name': 'Olejový filter', 'uom': 'ks', 'location_id': 102, 'place_code': 'B-05-01',
      'location_code': 'B-05-01', 'qty_to_pick': '1.000', 'later_at': null,
    },
  ];

HeaderProgress progress(WidgetTester tester) => tester.widget<HeaderProgress>(find.byType(HeaderProgress));

void main() {
  testWidgets('N4: the maker\'s QR code with a web address read instead of the EAN says so, not "wrong item"',
      (tester) async {
    final (server, hub) = await open(tester, FakeServer()..askAfterPick = null);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, 'http://qr.example.com/F6RD8O/A006ZD1E');
    expect(message(tester), 'To je QR kód výrobcu s webovou adresou — naskenuj čiarový kód (EAN) alebo zadaj kód ručne');
    await scan(tester, hub, '8580000000001'); // then the EAN goes on as usual
    await tester.tap(find.byKey(const Key('pick.confirm')));
    await tester.pumpAndSettle();
    expect(server.sent('pick').single, containsPair('task_id', 7));
  });

  testWidgets('N5: a tap beside the "Yes" button, not on it, answers the question (the Zebra edge taps did nothing)',
      (tester) async {
    final (server, hub) = await open(tester, twoRows());
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await tester.tap(find.byKey(const Key('pick.short')));
    await tester.pump(PadAnswer.armAfter);
    await tester.pumpAndSettle();
    final button = tester.getRect(find.byKey(const Key('ask.yes')));
    final zone = tester.getRect(find.byKey(const Key('ask.yes.zone')));
    expect(zone.bottom - button.bottom, greaterThanOrEqualTo(16), reason: 'no room under the button');
    await tester.tapAt(Offset(button.center.dx, (button.bottom + zone.bottom) / 2)); // under the button's edge
    await tester.pumpAndSettle();
    expect(server.sent('pick_short').single, containsPair('task_id', 7));

    await scan(tester, hub, 'B-05-01');
    await tester.tap(find.byKey(const Key('pick.short')));
    await tester.pump(PadAnswer.armAfter);
    await tester.pumpAndSettle();
    final no = tester.getRect(find.byKey(const Key('ask.no')));
    await tester.tapAt(Offset(no.left - 8, no.center.dy)); // left of "No", at the screen edge
    await tester.pumpAndSettle();
    expect(server.sent('pick_short'), hasLength(1), reason: 'a tap beside "No" answered yes');
    expect(find.byKey(const Key('ask.yes')), findsNothing);
  });

  testWidgets('N6: "Later" goes round the rest once, then says all are put off instead of going round again',
      (tester) async {
    final (server, hub) = await open(tester, twoRows());
    await scan(tester, hub, '000000000000000123');
    for (var i = 0; i < 5; i++) {
      await tester.tap(find.byKey(const Key('pick.later')));
      await tester.pumpAndSettle();
    }
    expect(server.sent('pick_later').map((x) => x['task_id']), [7, 8]);
    expect(message(tester), 'Všetky zvyšné miesta (2) si už odložil — choď na ne, alebo daj Nenašiel som');

    await scan(tester, hub, 'A-01-02'); // a pick starts a new round
    await scan(tester, hub, '8580000000001');
    await tester.tap(find.byKey(const Key('pick.confirm')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('pick.later')));
    await tester.pumpAndSettle();
    expect(server.sent('pick_later').map((x) => x['task_id']), [7, 8, 8]);
  });

  testWidgets('N7: back on a document the place counter goes on from the server, not from 0', (tester) async {
    final fake = twoRows()..placesDone = 2; // two places of the document picked before (another parcel)
    final (_, hub) = await open(tester, fake);
    expect((progress(tester).done, progress(tester).total), (2, 4));
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await tester.tap(find.byKey(const Key('pick.confirm')));
    await tester.pumpAndSettle();
    expect((progress(tester).done, progress(tester).total), (3, 4));
  });
}
