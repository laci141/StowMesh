import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import '../fake_server.dart';
import 'field_session.dart';

/// Field test #35 (11.12.2026, the picker on ZEBRA-01, 16:13–16:40, the first APK without a record of taps; the steps
/// come from his comment and the photos). On the second order he scanned a wrong place on purpose, then the right
/// one while the item was wanted: it was read as "another item", the pick at the wrong place was refused, scans at
/// the quantity step were ignored — stuck, he pressed "Not found" and the line went short although the item was
/// there. The keypad keys were eaten by the scanner input.
void main() {
  Map<String, Object?> row(int task, int order, String doc, int item, String qty) => {
        'task_id': task, 'order_id': order, 'erp_doc_no': doc, 'item_id': item,
        'sku': item == 40 ? 'BRZ-100' : 'FIL-200', 'item_name': item == 40 ? 'Brzdové platničky' : 'Olejový filter',
        'uom': 'ks', 'location_id': item == 40 ? 101 : 102, 'place_code': item == 40 ? 'A-01-02' : 'B-05-01',
        'location_code': item == 40 ? 'A-01-02' : 'B-05-01', 'qty_to_pick': qty, 'later_at': null,
      };

  FakeServer orders() => FakeServer()..strictFilters = true
    ..askAfterPick = null
    ..itemPlaces = {40: {101}, 41: {102}}
    ..stock = [
      FakeServer.stockRow(201, 40, 'A-01-02', 'A-01-02', '9.000'),
      FakeServer.stockRow(202, 41, 'B-05-01', 'B-05-01', '9.000'),
    ]
    ..pickRows = [row(7, 3, 'VY-002', 40, '2.000'), row(8, 3, 'VY-002', 41, '1.000')];

  testWidgets('field test #35: a wrong place on purpose, the right place at the item step, typed quantity',
      (tester) async {
    final s = await FieldSession.start(tester, 'skúška #35', orders());
    await s.tap('menu.pick');
    await s.tap('pick.order.3');
    await s.scan('000000000000000035');

    await s.step('16:20', 'a wrong location on purpose (neighbouring)', () async {
      await s.scan('A-01-03');
      expect(s.message, 'Na A-01-03 BRZ-100 podľa evidencie nie je. Naskenuj A-01-02.');
      expect(s.prompt, 'Naskenuj miesto A-01-02', reason: 'the wrong place was taken');
    });

    await s.step('16:21', 'right location, item, quantity typed on the reader keypad', () async {
      await s.scan('A-01-02');
      await s.scan('8580000000001');
      await s.tester.sendKeyEvent(LogicalKeyboardKey.backspace);
      await s.tester.sendKeyEvent(LogicalKeyboardKey.digit2);
      await tester.pumpAndSettle();
      expect(s.qty(), '2', reason: 'the keypad keys were eaten by the scanner input');
    });

    await s.step('16:22', 'a location scanned in the quantity step: back to the location, no stall', () async {
      await s.scan('A-01-02');
      expect(s.prompt, 'Naskenuj artikel', reason: 'a scan at the quantity step was ignored');
      await s.scan('8580000000001');
      expect(s.prompt, 'Skontroluj počet a potvrď');
      expect(s.qty(), '2');
      await s.tap('pick.confirm');
      expect(s.sent('pick').single, containsPair('qty', '2'));
      expect(s.sent('pick_short'), isEmpty, reason: 'the line went short although the item was there');
    });

    await s.step('16:25', 'second line, Uzavrieť balík', () async {
      await s.scan('B-05-01');
      await s.scan('8580000000099');
      await s.tap('pick.confirm');
      await s.tap('pick.close_parcel');
      expect(s.server.parcels['000000000000000035']!['status'], 'closed');
    });

    await s.nothingLost();
  });
}
