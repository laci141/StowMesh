import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';

import 'fake_server.dart';

void main() {
  Future<FakeServer> open(WidgetTester tester, {bool admin = true}) async {
    final server = FakeServer();
    if (admin) server.userCommands = [...server.userCommands, 'save_user'];
    final session = newSession(server);
    await session.start();
    await session.connect('http://10.0.0.5:8080', deviceToken);
    await session.login('jano', '1234');
    await tester.pumpWidget(StowmeshApp(session: session, scanner: ScanHub()));
    await tester.pumpAndSettle();
    return server;
  }

  Future<void> openScreen(WidgetTester tester) async {
    await tester.scrollUntilVisible(find.byKey(const Key('menu.users')), 200);
    await tester.tap(find.byKey(const Key('menu.users')));
    await tester.pumpAndSettle();
  }

  String text(WidgetTester tester, String key) => tester.widget<Text>(find.byKey(Key(key))).data!;

  testWidgets('without admin there is no tile', (tester) async {
    await open(tester, admin: false);
    expect(find.byKey(const Key('menu.users'), skipOffstage: false), findsNothing);
  });

  testWidgets('the list shows rights; a service account cannot be opened', (tester) async {
    await open(tester);
    await openScreen(tester);
    expect(text(tester, 'usr.roles.dielna'), 'Zakladanie lokácií, Príjem a zaskladnenie');
    expect(text(tester, 'usr.roles.erp'), 'služobný účet');
    await tester.tap(find.byKey(const Key('usr.row.erp')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('usr.name')), findsNothing);
  });

  testWidgets('new person with rights, then a PIN', (tester) async {
    final server = await open(tester);
    await openScreen(tester);
    await tester.tap(find.byKey(const Key('usr.add')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('usr.pin')), findsNothing); // a PIN only after the person exists

    await tester.enterText(find.byKey(const Key('usr.login')), 'x');
    await tester.enterText(find.byKey(const Key('usr.name')), 'Fero');
    await tester.tap(find.byKey(const Key('usr.save')));
    await tester.pumpAndSettle();
    expect(server.sent('save_user'), isEmpty); // a one-letter login is refused at once

    await tester.enterText(find.byKey(const Key('usr.login')), 'fero');
    await tester.tap(find.byKey(const Key('usr.role.locations')));
    await tester.tap(find.byKey(const Key('usr.role.receiver')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('usr.save')));
    await tester.pumpAndSettle();
    final sent = server.sent('save_user').single;
    expect((sent['login'], sent['name'], sent['is_active']), ('fero', 'Fero', true));
    expect(sent['roles'], ['receiver', 'locations']);
    expect(text(tester, 'work.message'), 'Založený — fero');

    await tester.ensureVisible(find.byKey(const Key('usr.set_pin')));
    await tester.enterText(find.byKey(const Key('usr.pin')), '12');
    await tester.tap(find.byKey(const Key('usr.set_pin')));
    await tester.pumpAndSettle();
    expect(server.pins, isEmpty);
    await tester.tap(find.byKey(const Key('usr.pin_generate')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('usr.set_pin')));
    await tester.pumpAndSettle();
    expect(server.pins['fero'], matches(RegExp(r'^\d{6}$')));
    expect(text(tester, 'work.message'), contains(server.pins['fero']!));

    await tester.tap(find.byType(BackButton)); // back = the list, with the new person
    await tester.pumpAndSettle();
    expect(text(tester, 'usr.roles.fero'), 'Zakladanie lokácií, Príjem a zaskladnenie'); // PIN set: no "bez PIN"
  });

  testWidgets('own admin role cannot be taken: the server refusal is shown', (tester) async {
    final server = await open(tester);
    await openScreen(tester);
    await tester.tap(find.byKey(const Key('usr.row.jano')));
    await tester.pumpAndSettle();
    expect(tester.widget<TextField>(find.byKey(const Key('usr.login'))).enabled, isFalse);
    await tester.tap(find.byKey(const Key('usr.role.admin')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('usr.save')));
    await tester.pumpAndSettle();
    expect(server.sent('save_user').single['roles'], isEmpty);
    expect(text(tester, 'work.message'), 'Vlastnú rolu admin si vziať ani sa vypnúť nemôžeš');
    expect(find.byKey(const Key('work.error')), findsOneWidget);
  });

  testWidgets('switching a person off', (tester) async {
    final server = await open(tester);
    await openScreen(tester);
    await tester.tap(find.byKey(const Key('usr.row.dielna')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('usr.active')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('usr.save')));
    await tester.pumpAndSettle();
    expect(server.sent('save_user').single['is_active'], isFalse);
    await tester.tap(find.byType(BackButton));
    await tester.pumpAndSettle();
    expect(text(tester, 'usr.roles.dielna'), 'Zakladanie lokácií, Príjem a zaskladnenie · vypnutý');
  });
}
