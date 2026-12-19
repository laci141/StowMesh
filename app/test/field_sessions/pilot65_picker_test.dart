import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import '../fake_server.dart';
import 'field_session.dart';

/// Field test #65 (16.12.2026, the picker on ZEBRA-01, 13:56–14:44, record 1216_1356): the first picking with parcel
/// labels. Then: labels scanned on the menu and on the list, a wrong item, "+" over the task (refused by the server
/// 3×), an EAN when the place was wanted ("place not in the system"), "−" to 0 and Confirm ("enter a number above
/// zero" 3×), eight labels in a row while the place was wanted, and a parcel of an order not found anywhere that
/// could not be closed ("the parcel is empty — cancel it" 3×).
void main() {
  const label = '000000000000000123';
  const label2 = '000000000000000456';

  FakeServer orders() => FakeServer()..strictFilters = true
    ..itemPlaces = {40: {101}, 41: {102}}
    ..stock = [
      FakeServer.stockRow(201, 40, 'A-01-02', 'A-01-02', '5.000'),
      FakeServer.stockRow(202, 41, 'B-05-01', 'B-05-01', '3.000'),
    ]
    ..pickRows = [
      {
        'task_id': 7, 'order_id': 3, 'erp_doc_no': 'VY-001', 'item_id': 40, 'sku': 'BRZ-100',
        'item_name': 'Brzdové platničky', 'uom': 'ks', 'location_id': 101, 'place_code': 'A-01-02',
        'location_code': 'A-01-02', 'qty_to_pick': '1.000', 'later_at': null,
      },
      {
        'task_id': 8, 'order_id': 3, 'erp_doc_no': 'VY-001', 'item_id': 41, 'sku': 'FIL-200',
        'item_name': 'Olejový filter', 'uom': 'ks', 'location_id': 102, 'place_code': 'B-05-01',
        'location_code': 'B-05-01', 'qty_to_pick': '1.000', 'later_at': null,
      },
      {
        'task_id': 9, 'order_id': 4, 'erp_doc_no': 'VY-002', 'item_id': 40, 'sku': 'BRZ-100',
        'item_name': 'Brzdové platničky', 'uom': 'ks', 'location_id': 101, 'place_code': 'A-01-02',
        'location_code': 'A-01-02', 'qty_to_pick': '1.000', 'later_at': null,
      },
    ];

  testWidgets('field test #65: the first picking with parcels, every mistake of the record', (tester) async {
    final s = await FieldSession.start(tester, 'skúška #65', orders());

    await s.step('13:58', 'parcel label scanned on the menu', () async {
      await s.scan(label);
      expect(s.snack, 'Najprv ťukni na prácu, ktorú ideš robiť');
      expect(s.sent('open_parcel'), isEmpty);
    });

    await s.step('13:59', 'Vychystávanie, then three labels on the issue list', () async {
      await s.tap('menu.pick');
      for (final l in [label, label2, label]) {
        await s.scan(l);
        expect(s.snack, 'To je štítok balíka. Najprv ťukni na výdajku, štítok naskenuj až v nej');
      }
      expect(s.sent('open_parcel'), isEmpty);
    });

    await s.step('14:00', 'tap on the issue, a new label', () async {
      await s.tap('pick.order.3');
      expect(s.prompt, 'Naskenuj štítok balíka');
      await s.scan(label);
      expect(s.sent('open_parcel'), hasLength(1));
      expect(s.prompt, 'Naskenuj miesto A-01-02');
    });

    await s.step('14:01', 'location, then a foreign EAN instead of the item', () async {
      await s.scan('A-01-02');
      await s.scan('6923570457125');
      expect(s.message, contains('6923570457125'));
      expect(s.sent('pick'), isEmpty);
      expect(s.prompt, 'Naskenuj artikel');
    });

    await s.step('14:03', 'right item, „+“ above the task (server refused over_pick)', () async {
      await s.scan('8580000000001');
      await s.tapIcon(Icons.add);
      expect(s.qty(), '1', reason: '+ went over what the task asks');
    });

    await s.step('14:01', 'Potvrdiť, question about the location: Áno', () async {
      await s.tap('pick.confirm');
      await s.answer('yes');
      expect(s.sent('pick').single, containsPair('qty', '1'));
      expect(s.sent('answer_check'), hasLength(1));
      expect(s.prompt, 'Naskenuj miesto B-05-01');
    });

    await s.step('14:04', 'item EAN while a location is expected („miesto nie je v systéme“)', () async {
      await s.scan('8580000000099');
      expect(s.message, 'To je artikel. Najprv naskenuj miesto B-05-01, potom artikel');
      expect(s.prompt, 'Naskenuj miesto B-05-01');
    });

    await s.step('14:28', 'eight labels in a row while a location is expected', () async {
      for (var i = 0; i < 8; i++) {
        await s.scan('0200000703900001${(60 + i).toString().padLeft(2, '0')}');
        expect(s.message, 'To je štítok balíka. Balík už máš otvorený — teraz naskenuj miesto B-05-01');
      }
      expect(s.sent('open_parcel'), hasLength(1));
    });

    await s.step('14:07', 'neighbouring location where the records do not have the item', () async {
      await s.scan('A-01-03');
      expect(s.message, 'Na A-01-03 FIL-200 podľa evidencie nie je. Naskenuj B-05-01.');
      expect(s.sent('pick'), hasLength(1));
    });

    await s.step('14:06', '„−“ to 0 and Potvrdiť („zadaj počet väčší ako nula“ 3×)', () async {
      await s.scan('B-05-01');
      await s.scan('8580000000099');
      await s.tapIcon(Icons.remove);
      expect(s.qty(), '0');
      expect(find.byKey(const Key('pick.confirm')), findsNothing, reason: 'Confirm 0 is no step');
      expect(find.byKey(const Key('pick.nothing_here')), findsOneWidget);
    });

    await s.step('14:05', 'back to 1 pc, Potvrdiť, question about the location: Nie → issue done', () async {
      await s.tapIcon(Icons.add);
      await s.tap('pick.confirm');
      await s.answer('no');
      expect(s.sent('pick'), hasLength(2));
      expect(find.byKey(const Key('pick.close_parcel')), findsOneWidget);
    });

    await s.step('14:13', 'Uzavrieť balík → list, issue gone', () async {
      await s.tap('pick.close_parcel');
      expect(s.server.parcels[label]!['status'], 'closed');
      expect(find.byKey(const Key('pick.order.3')), findsNothing);
      expect(find.byKey(const Key('pick.order.4')), findsOneWidget);
    });

    await s.step('14:29', 'second issue: a new label, Neskôr, Nenašiel som', () async {
      await s.tap('pick.order.4');
      await s.scan(label2);
      await s.tap('pick.later');
      await s.tap('pick.short');
      await s.answer('yes');
      expect(s.sent('pick_short'), hasLength(1));
    });

    await s.step('14:30', 'Uzavrieť on an empty parcel (server 3× „balík je prázdny — zruš ho“)', () async {
      await s.tap('pick.close_parcel');
      expect(s.server.parcels[label2]!['status'], 'cancelled', reason: 'the empty parcel was not cancelled');
      expect(find.byKey(const Key('pick.order.4')), findsNothing);
    });

    await s.nothingLost();
  });
}
