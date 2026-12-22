import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/screens/new_goods.dart';

import 'loans_test.dart' show open, scan, tap, message;
import 'review_helpers.dart' show typeOnKeypad;

final _jpeg = Uint8List.fromList([0xff, 0xd8, 0xff, 0xe0, ...List.filled(40, 1)]);

void main() {
  setUp(() => takeGoodsPhoto = ({required bool gallery}) async => _jpeg);

  testWidgets('new goods: photo, maker\'s barcode, our tag, place, count and note go to the queue', (tester) async {
    final (server, hub) = await open(tester, ['capture_new_goods'], 'menu.new_goods');
    expect(find.byKey(const Key('ng.hint')), findsOneWidget);
    await tap(tester, 'ng.save');                                         // nothing yet: a photo is needed
    expect(message(tester), 'Odfoť tovar — bez fotky ho kancelária nespozná');
    await tap(tester, 'ng.take');
    await tap(tester, 'ng.gallery');
    expect(find.byKey(const Key('ng.photo.1')), findsOneWidget);
    await tap(tester, 'ng.photo.1.remove');
    expect(find.byKey(const Key('ng.photo.1')), findsNothing);
    await scan(tester, hub, '8580000000001');                             // the warehouse knows this one
    expect(message(tester), 'Tento kód sklad pozná: BRZ-100 Brzdové platničky — prijmi ho v Príjme bez dokladu');
    expect(tester.widget<Text>(find.byKey(const Key('ng.barcode'))).data, 'nenaskenované');
    await scan(tester, hub, '4006381333931');
    await scan(tester, hub, 'tg0000000026');
    await scan(tester, hub, 'B-05-01');
    expect(tester.widget<Text>(find.byKey(const Key('ng.barcode'))).data, '4006381333931');
    expect(tester.widget<Text>(find.byKey(const Key('ng.tag'))).data, 'TG0000000026');
    expect(tester.widget<Text>(find.byKey(const Key('ng.place'))).data, 'B-05-01');
    await typeOnKeypad(tester, '3');
    await tester.enterText(find.byKey(const Key('ng.note')), 'Den Braven 13 kg');
    await tap(tester, 'ng.save');
    final sent = server.sent('capture_new_goods').single;
    expect((sent['qty'], sent['barcode'], sent['tag_code'], sent['location_id'], sent['note']),
        ('3', '4006381333931', 'TG0000000026', 102, 'Den Braven 13 kg'));
    expect(sent['photos'], [{'content_type': 'image/jpeg', 'data_base64': base64Encode(_jpeg)}]);
    expect(sent.containsKey('warehouse_id'), isFalse);                    // the server takes it from the place
    expect(message(tester), 'Uložené do frontu ako riadok 70');
    expect(find.byKey(const Key('ng.photo.0')), findsNothing);            // ready for the next goods
    expect(tester.widget<Text>(find.byKey(const Key('ng.place'))).data, 'nenaskenované');
  });

  testWidgets('the same barcode already waiting needs no photo; without a place nothing is sent for it', (tester) async {
    final (server, hub) = await open(tester, ['capture_new_goods'], 'menu.new_goods');
    server.newGoods.add({'new_goods_id': 5, 'barcode': '4006381333931', 'status': 'waiting'});
    final before = server.calls.length;
    await scan(tester, hub, '4006381333931');
    expect(find.byKey(const Key('ng.same')), findsOneWidget);
    expect(server.calls.skip(before), ['GET /v1/scan']); // #2 A21: one call for a scan, the waiting rows come with it
    await tap(tester, 'ng.save');
    final sent = server.sent('capture_new_goods').single;
    expect((sent['barcode'], sent['qty']), ('4006381333931', '1'));
    expect(sent['photos'], isEmpty);
    expect(sent.containsKey('location_id'), isFalse);
  });

  testWidgets('AI review v19 #2 A3: a code of the label shape is our new label only after a yes, else the maker\'s code',
      (tester) async {
    final (server, hub) = await open(tester, ['capture_new_goods'], 'menu.new_goods');
    server.tagPatterns = const [r'[0-9A-V][1-9A-C](0[1-9]|[12][0-9]|3[01])[0-9A-Q][0-9A-V]{3}'];
    await tap(tester, 'ng.take');
    await tap(tester, 'ng.gallery');
    await scan(tester, hub, '6C21K9B1');
    expect(find.text('Je 6C21K9B1 nová nálepka, ktorú teraz lepíš?'), findsOneWidget);
    await tap(tester, 'ask.no');                                          // the maker's code of the goods
    expect(tester.widget<Text>(find.byKey(const Key('ng.barcode'))).data, '6C21K9B1');
    expect(tester.widget<Text>(find.byKey(const Key('ng.tag'))).data, 'nenaskenované');

    await scan(tester, hub, '6C21K9B2');
    await tester.pump(const Duration(seconds: 1));                        // a careful question: too early is not taken
    await tap(tester, 'ask.yes');
    expect(tester.widget<Text>(find.byKey(const Key('ng.tag'))).data, '6C21K9B2');
    await tap(tester, 'ng.save');
    final sent = server.sent('capture_new_goods').single;
    expect((sent['barcode'], sent['tag_code'], sent['adopt']), ('6C21K9B1', '6C21K9B2', true));
  });

  testWidgets('without the command there is no tile', (tester) async {
    await open(tester, ['receive_free'], 'menu.receive_free');
    expect(find.byKey(const Key('menu.new_goods'), skipOffstage: false), findsNothing);
  });

  test('photo type by its first bytes', () {
    expect(photoType(_jpeg), 'image/jpeg');
    expect(photoType(Uint8List.fromList([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0])), 'image/png');
    expect(photoType(Uint8List.fromList(utf8.encode('GIF89a......'))), isNull);
  });
}
