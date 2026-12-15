import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/screens/locations.dart';

import 'fake_server.dart';

void main() {
  test('racks typed by hand', () {
    expect(parseRacks('a b,c'), ['A', 'B', 'C']);
    expect(parseRacks('A-D'), ['A', 'B', 'C', 'D']);
    expect(parseRacks(' R1 ; R2 '), ['R1', 'R2']);
    expect(parseRacks(''), isNull);
    expect(parseRacks('D-A'), isNull);
    expect(parseRacks('A/1'), isNull);
    expect(parseRacks('ABCDEFG'), isNull);
  });

  Future<(FakeServer, ScanHub)> open(WidgetTester tester, {bool allowed = true}) async {
    final server = FakeServer();
    if (allowed) server.userCommands = [...server.userCommands, 'create_location', 'create_locations'];
    final session = newSession(server);
    final hub = ScanHub();
    await session.start();
    await session.connect('http://10.0.0.5:8080', deviceToken);
    await session.login('jano', '1234');
    await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
    await tester.pumpAndSettle();
    return (server, hub);
  }

  Future<void> openScreen(WidgetTester tester) async {
    await tester.scrollUntilVisible(find.byKey(const Key('menu.locations')), 200);
    await tester.tap(find.byKey(const Key('menu.locations')));
    await tester.pumpAndSettle();
  }

  String message(WidgetTester tester) => tester.widget<Text>(find.byKey(const Key('work.message'))).data!;

  testWidgets('without the right there is no tile', (tester) async {
    await open(tester, allowed: false);
    expect(find.byKey(const Key('menu.locations'), skipOffstage: false), findsNothing);
  });

  testWidgets('one place: zone, scan of the label, create; the same code again is refused', (tester) async {
    final (server, hub) = await open(tester);
    await openScreen(tester);

    hub.add(Scan('b-01-1', ScanSource.device));
    await tester.pumpAndSettle();
    expect(tester.widget<Text>(find.byKey(const Key('scan.target'))).data, 'B-01-1');
    await tester.tap(find.byKey(const Key('loc.create')));
    await tester.pumpAndSettle();
    expect(message(tester), 'Najprv zadaj zónu');                // nothing sent without a zone
    expect(server.sent('create_location'), isEmpty);

    await tester.tap(find.byKey(const Key('loc.zone.A')));          // an existing zone from the list
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('loc.create')));
    await tester.pumpAndSettle();
    expect(message(tester), 'Založené — B-01-1');
    final sent = server.sent('create_location').single;
    expect((sent['code'], sent['zone_code'], sent['warehouse_id']), ('B-01-1', 'A', 1));
    expect(find.byKey(const Key('scan.target')), findsNothing);    // ready for the next label

    hub.add(Scan('B-01-1', ScanSource.device));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('loc.create')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('work.error')), findsOneWidget);
  });

  testWidgets('rack layout: codes shown first, then created all at once after yes', (tester) async {
    final (server, _) = await open(tester);
    await openScreen(tester);
    await tester.tap(find.byKey(const Key('loc.layout')));
    await tester.pumpAndSettle();

    await tester.enterText(find.byKey(const Key('loc.zone')), 'dielna');
    await tester.enterText(find.byKey(const Key('loc.racks')), 'a-b');
    await tester.enterText(find.byKey(const Key('loc.sections')), '2');
    await tester.enterText(find.byKey(const Key('loc.shelves')), '3');
    await tester.tap(find.byKey(const Key('loc.preview')));
    await tester.pumpAndSettle();
    final preview = server.sent('create_locations').single;
    expect(preview['preview'], isTrue);
    expect(preview['zone_code'], 'DIELNA');
    expect(preview['template'], {'racks': ['A', 'B'], 'sections': 2, 'shelves': 3});
    expect(tester.widget<Text>(find.byKey(const Key('loc.summary'))).data, 'Miesta: 12 · A-01-1 … B-02-3');

    await tester.enterText(find.byKey(const Key('loc.shelves')), '4');  // a change hides the old preview
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('loc.summary')), findsNothing);
    await tester.tap(find.byKey(const Key('loc.preview')));
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('loc.create_n')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('ask.yes')));
    await tester.pumpAndSettle();
    final made = server.sent('create_locations').last;
    expect(made['preview'], isNull);
    expect((made['codes'] as List).length, 16);
    expect(message(tester), 'Založené: 16');
    expect(server.createdLocations.first, 'A-01-1');
  });

  testWidgets('rack layout with a code that exists: conflicts shown, no create button', (tester) async {
    final (server, _) = await open(tester);
    server.createdLocations.add('C-2');
    await openScreen(tester);
    await tester.tap(find.byKey(const Key('loc.layout')));
    await tester.pumpAndSettle();
    await tester.enterText(find.byKey(const Key('loc.zone')), 'A');
    await tester.enterText(find.byKey(const Key('loc.racks')), 'C');
    await tester.enterText(find.byKey(const Key('loc.shelves')), '3');
    await tester.tap(find.byKey(const Key('loc.preview')));
    await tester.pumpAndSettle();
    expect(tester.widget<Text>(find.byKey(const Key('loc.conflicts'))).data, 'Nedajú sa založiť: C-2');
    expect(find.byKey(const Key('loc.create_n')), findsNothing);

    await tester.enterText(find.byKey(const Key('loc.racks')), 'C/');
    await tester.tap(find.byKey(const Key('loc.preview')));
    await tester.pumpAndSettle();
    expect(message(tester), 'Vyplň regály a čísla sekcií a políc');
    expect(server.sent('create_locations').length, 1);
  });
}
