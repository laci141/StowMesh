import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'fake_server.dart';
import 'review_helpers.dart';
import 'zebra_screen.dart';

/// Info on the reader (Stowmesh-private P3.2, with P3.3): scan goods or a place — where the goods lie
/// and how many, what lies on the place, the last movements. Only reading.
void main() {
  setUpAll(loadRealFonts);

  Future<void> open(WidgetTester tester, FakeServer server, String code) async {
    final (_, hub) = await openTile(tester, server, 'menu.info');
    await scan(tester, hub, code);
  }

  testWidgets('P3.2 an EAN: the goods, where they lie and how many (reserved said), total and free, movements',
      (tester) async {
    final server = FakeServer();
    await open(tester, server, '8580000000001');
    expect(find.byKey(const Key('info.sku')), findsOneWidget);
    expect(find.text('BRZ-100'), findsOneWidget);
    expect(find.byKey(const Key('info.found_by')), findsNothing, reason: 'an EAN needs no explanation');
    expect(find.text('Spolu 13 ks, voľné 12'), findsOneWidget);
    expect(find.descendant(of: find.byKey(const Key('info.stock.201')), matching: find.text('RAMPA')), findsOneWidget);
    expect(find.descendant(of: find.byKey(const Key('info.stock.203')), matching: find.text('rezervované 1')),
        findsOneWidget);
    await tester.scrollUntilVisible(find.byKey(const Key('info.move.1')), 100,
        scrollable: find.descendant(of: find.byKey(const Key('info.list')), matching: find.byType(Scrollable)));
    expect(find.text('Presun'), findsOneWidget, reason: 'putaway is a move (Peter 21.12.2026)');
    expect(find.text('RAMPA → B-05-01'), findsOneWidget);
    expect(find.text('— → RAMPA'), findsOneWidget);
    expect(server.commands, isEmpty, reason: 'Info writes nothing');
  });

  testWidgets('P3.3 an OE code of two makers: both offered with the kind, a tap shows the chosen one',
      (tester) async {
    final server = FakeServer();
    await open(tester, server, '1K0 698-151');
    expect(find.byKey(const Key('info.choose')), findsOneWidget);
    expect(find.byKey(const Key('info.choice.40')), findsOneWidget);
    expect(find.byKey(const Key('info.choice.41')), findsOneWidget);
    expect(find.text('FIL-200 · OE'), findsOneWidget);
    await tester.tap(find.byKey(const Key('info.choice.41')));
    await tester.pumpAndSettle();
    expect(find.text('FIL-200'), findsOneWidget);
    expect(find.text('nájdené podľa kódu OE'), findsOneWidget);
    expect(find.descendant(of: find.byKey(const Key('info.stock.202')), matching: find.text('nálepka TG0000000034')),
        findsOneWidget);
    expect(find.byKey(const Key('info.no_moves')), findsOneWidget);
  });

  testWidgets('P3.2 a place: what lies there (a tag said), a tap on goods shows the goods, on a place the place',
      (tester) async {
    final server = FakeServer();
    await open(tester, server, 'rampa');
    expect(find.byKey(const Key('info.place')), findsOneWidget);
    expect(find.text('Riadkov zásoby: 2'), findsOneWidget);
    expect(find.descendant(of: find.byKey(const Key('info.stock.202')), matching: find.text('FIL-200 · nálepka TG0000000034')),
        findsOneWidget);
    await tester.tap(find.byKey(const Key('info.stock.201')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('info.sku')), findsOneWidget);
    await tester.tap(find.byKey(const Key('info.stock.203')));
    await tester.pumpAndSettle();
    expect(tester.widget<Text>(find.byKey(const Key('info.place'))).data, 'B-05-01');
  });

  testWidgets('P3.2 a tag: its goods and the place it is on', (tester) async {
    final server = FakeServer();
    await open(tester, server, 'TG0000000034');
    expect(tester.widget<Text>(find.byKey(const Key('info.place'))).data, 'TG0000000034');
    expect(find.text('na mieste RAMPA'), findsOneWidget);
    expect(find.byKey(const Key('info.stock.202')), findsOneWidget);
  });

  testWidgets('P3.2 an unknown code is said, nothing is shown', (tester) async {
    final server = FakeServer();
    await open(tester, server, 'NIC-TAKE');
    expect(message(tester), 'Kód NIC-TAKE nepoznám — nie je to tovar ani miesto');
    expect(find.byKey(const Key('info.sku')), findsNothing);
    expect(find.byKey(const Key('info.place')), findsNothing);
  });

  testWidgets('P3.2 a tap on the name opens the photos and codes of the goods', (tester) async {
    final server = FakeServer();
    await open(tester, server, 'BRZ-100');
    await tester.tap(find.byKey(const Key('info.item_name')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('item.photos')), findsOneWidget);
  });

  testWidgets('P3.2 Zebra with the largest font: the goods and their places fit, nothing overflows', (tester) async {
    useZebraScreen(tester, fontScale: 1.3);
    final server = FakeServer();
    await open(tester, server, '8580000000001');
    expect(tester.takeException(), isNull);
    expect(find.byKey(const Key('info.stock.201')), findsOneWidget);
  });
}
