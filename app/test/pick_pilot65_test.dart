import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'review_helpers.dart';

/// The picker's pilot test #65 (16.12.2026): what he did not understand or what did nothing.
void main() {
  Future<void> back(WidgetTester tester) async {
    await tester.binding.handlePopRoute();
    await tester.pumpAndSettle();
  }

  String? snack(WidgetTester tester) {
    final f = find.descendant(of: find.byKey(const Key('scan.not_here')), matching: find.byType(Text));
    return f.evaluate().isEmpty ? null : tester.widget<Text>(f.first).data;
  }

  testWidgets('the list shows orders, not places; a scan on the list or the menu says what to do', (tester) async {
    final (_, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await back(tester);
    expect(find.byKey(const Key('pick.order.3')), findsOneWidget); // two places, one order card
    expect(find.text('1 doklad'), findsOneWidget);
    expect(find.text('VY-001'), findsOneWidget);

    await scan(tester, hub, '020000070390000230'); // parcel label on the list
    expect(snack(tester), 'To je štítok balíka. Najprv ťukni na výdajku, štítok naskenuj až v nej');
    await scan(tester, hub, 'A-01-02');
    expect(snack(tester), 'Najprv ťukni na výdajku v zozname');

    await back(tester); // menu
    await scan(tester, hub, '020000070390000230');
    expect(snack(tester), 'Najprv ťukni na prácu, ktorú ideš robiť');
  });

  testWidgets('a parcel label or the item while the place is expected is named, not "place not in the system"',
      (tester) async {
    final (_, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await scan(tester, hub, '000000000000000123');
    expect(prompt(tester), 'Naskenuj miesto A-01-02');

    await scan(tester, hub, '020000070390000230');
    expect(message(tester), 'To je štítok balíka. Balík už máš otvorený — teraz naskenuj miesto A-01-02');
    await scan(tester, hub, '8580000000001');
    expect(message(tester), 'To je artikel. Najprv naskenuj miesto A-01-02, potom artikel');
    expect(prompt(tester), 'Naskenuj miesto A-01-02');

    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '020000070390000230');
    expect(message(tester), 'To je štítok balíka. Balík už máš otvorený — teraz naskenuj artikel BRZ-100');
  });

  testWidgets('+ stops at what the place has for the task, − at 0 (design/17 V-M2); quantities without ",000"', (tester) async {
    final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await scan(tester, hub, '000000000000000123');
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    expect(field(tester, 'pick.qty'), '2');
    await tester.tap(find.widgetWithIcon(IconButton, Icons.add).last);
    await tester.pumpAndSettle();
    expect(field(tester, 'pick.qty'), '2');
    for (var i = 0; i < 3; i++) {
      await tester.tap(find.widgetWithIcon(IconButton, Icons.remove).last);
      await tester.pumpAndSettle();
    }
    expect(field(tester, 'pick.qty'), '0');
    expect(find.byKey(const Key('pick.nothing_here')), findsOneWidget);

    await tester.enterText(find.byKey(const Key('pick.qty')), '5'); // typed over the task
    await tester.pump(); // "Nič tu nie je" turns back into Potvrdiť
    await tester.tap(find.byKey(const Key('pick.confirm')));
    await tester.pumpAndSettle();
    expect(message(tester), 'Z tohto miesta treba vziať najviac 2 ks');
    expect(server.picks, 0);
    expect(find.byKey(const Key('pick.qty')), findsOneWidget); // still at the quantity, nothing to scan again
  });

  // design/17 V-B2 replaces the silent take-over: back on the order, its open parcel is asked for by its label
  testWidgets('back on the order its open parcel is scanned again, no second label', (tester) async {
    final (server, hub, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
    await scan(tester, hub, '000000000000000123');
    expect(prompt(tester), 'Naskenuj miesto A-01-02');
    await back(tester);
    await tester.tap(find.byKey(const Key('pick.order.3')));
    await tester.pumpAndSettle();
    expect(prompt(tester), 'Pokračuj do balíka …0123 — naskenuj jeho štítok');
    await scan(tester, hub, '000000000000000123');
    expect(prompt(tester), 'Naskenuj miesto A-01-02');
    expect(find.text('Balík …0123', findRichText: true), findsWidgets);
    expect(server.sent('open_parcel'), hasLength(1));
  });
}
