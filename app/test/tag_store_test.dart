import 'dart:math';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';

import 'fake_server.dart';
import 'putaway_test.dart' show message, prompt, scan;

/// Logged-in app on the screen storing tags on a place.
Future<(FakeServer, ScanHub)> openTagStore(WidgetTester tester,
    {List<String> extra = const [], String batchMove = 'items'}) async {
  final server = FakeServer()..batchMove = batchMove;
  server.userCommands = [...server.userCommands, ...extra];
  server.stock.add(FakeServer.stockRow(204, 40, '1127D1LD', 'NEZARADENE', '1.000'));
  server.stock.add(FakeServer.stockRow(205, 41, '1127D1LE', 'NEZARADENE', '2.000'));
  final session = newSession(server);
  final scanner = ScanHub();
  scanner.startKeyboard();
  addTearDown(scanner.dispose);
  await session.start();
  await session.connect('http://10.0.0.5:8080', deviceToken);
  await session.login('jano', '1234');
  await tester.pumpWidget(StowmeshApp(session: session, scanner: scanner));
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('menu.putaway'))); // one Presun tile, the series inside (21.12.)
  await tester.pumpAndSettle();
  await tester.tap(find.byKey(const Key('put.batch')));
  await tester.pumpAndSettle();
  return (server, scanner);
}

void main() {
  testWidgets('place once, then a series of taken-over tags; each scan moves the whole tag', (tester) async {
    final (server, hub) = await openTagStore(tester);
    expect(prompt(tester), 'Naskenuj miesto, kam tovar presúvaš');

    await scan(tester, hub, '1127D1LD');                                  // a tag before the place
    expect(message(tester), '1127D1LD: najprv naskenuj miesto, kam to ide');
    expect(server.sent('tag_move'), isEmpty);

    await scan(tester, hub, 'b-05-01');
    expect(find.byKey(const Key('ts.place')), findsOneWidget);
    expect(prompt(tester), 'Naskenuj veci pre B-05-01 (iné miesto = naskenuj ho)');

    await scan(tester, hub, '1127d1ld');                                  // the reader may send lower case
    await scan(tester, hub, '1127D1LE');
    final steps = server.sent('tag_move').toList();
    expect(steps, hasLength(2));
    expect(steps[0], containsPair('tag_code', '1127D1LD'));
    expect(steps[0], containsPair('to_location_id', 102));
    expect(steps[1], containsPair('tag_code', '1127D1LE'));
    expect([for (final s in steps) s['step_item_id']], [40, 41]);        // review v22 A5: a restore gives tag codes out again
    expect(steps.map((s) => s['step_id']).toSet(), hasLength(2));
    expect(message(tester), '1127D1LE (FIL-200) uložená na B-05-01');
    expect(find.text('Uložené na B-05-01: 2'), findsOneWidget);
    expect(find.byKey(const Key('ts.tag.1127D1LD')), findsOneWidget);
    expect(server.stock.where((s) => s['place_code'] == 'B-05-01'), hasLength(3));

    await scan(tester, hub, '1127D1LD');                                  // scanned again: already here, no step
    expect(message(tester), '1127D1LD (BRZ-100) už leží na B-05-01');
    expect(server.sent('tag_move'), hasLength(2));
    expect(find.text('Uložené na B-05-01: 2'), findsOneWidget);

    await scan(tester, hub, 'A-01-02');                                   // another place: the series goes on there
    expect(find.text('Uložené na A-01-02: 0'), findsOneWidget);
    await scan(tester, hub, '1127D1LD');                                  // put on the wrong shelf before: moved again
    expect(server.sent('tag_move').last, containsPair('to_location_id', 101));
    expect(message(tester), '1127D1LD (BRZ-100) uložená na A-01-02');

    await scan(tester, hub, 'XYZ-1');
    expect(message(tester), 'XYZ-1 nie je miesto, nálepka ani artikel');
  });

  testWidgets('Z82: an issued tag found on a shelf is put back with a count up to what was issued', (tester) async {
    final (server, hub) = await openTagStore(tester);
    await scan(tester, hub, '1C22C8AK');                                  // before the place: says so, no question
    expect(message(tester), '1C22C8AK: najprv naskenuj miesto, kam to ide');
    expect(find.byKey(const Key('ts.issued')), findsNothing);

    await scan(tester, hub, 'B-05-01');
    await scan(tester, hub, '1C22C8AK');
    expect(message(tester), 'Nálepka 1C22C8AK bola vyskladnená. Naskladniť späť na B-05-01?');
    expect(find.text('Vyskladnené 20. 1. 2022: 10 ks'), findsOneWidget);
    expect(find.text('Zamestnanec 17 – súkromná spotreba'), findsOneWidget);
    expect(tester.widget<TextField>(find.byKey(const Key('ts.qty'))).controller!.text, '10');

    await tester.enterText(find.byKey(const Key('ts.qty')), '12');       // more than was issued
    await tester.tap(find.byKey(const Key('ts.return')));
    await tester.pumpAndSettle();
    expect(message(tester), 'Najviac 10 ks — toľko bolo na nálepke vyskladnené');
    expect(server.sent('tag_return'), isEmpty);

    await tester.enterText(find.byKey(const Key('ts.qty')), '8');
    await tester.tap(find.byKey(const Key('ts.return')));
    await tester.pumpAndSettle();
    final step = server.sent('tag_return').single;
    expect(step, containsPair('tag_code', '1C22C8AK'));
    expect(step, containsPair('to_location_id', 102));
    expect(step, containsPair('qty', '8'));
    expect(step['step_item_id'], 42);
    expect(message(tester), '1C22C8AK (UHOLNIK-90) naskladnená späť na B-05-01: 8');
    expect(find.byKey(const Key('ts.issued')), findsNothing);
    expect(find.text('Uložené na B-05-01: 1'), findsOneWidget);

    await scan(tester, hub, '1C22C8AK');                                  // now an ordinary tag on the place
    expect(message(tester), '1C22C8AK (UHOLNIK-90) už leží na B-05-01');
    expect(server.sent('tag_return'), hasLength(1));
  });

  testWidgets('Z82: "do not return" closes the question; a code typed with O for zero is corrected', (tester) async {
    final (server, hub) = await openTagStore(tester);
    await scan(tester, hub, 'B-05-01');
    await scan(tester, hub, '1C22C8AK');
    await tester.tap(find.byKey(const Key('ts.not_return')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('ts.issued')), findsNothing);
    expect(server.sent('tag_return'), isEmpty);

    await scan(tester, hub, '1B18FPON');                                  // a scanner reads exactly: no guessing
    expect(message(tester), '1B18FPON nie je miesto, nálepka ani artikel');
    await scan(tester, hub, '1B18FPON', ScanSource.manual);
    expect(message(tester),
        'Kód 1B18FPON opravený na 1B18FP0N · Nálepka 1B18FP0N bola vyskladnená. Naskladniť späť na B-05-01?');
    await tester.tap(find.byKey(const Key('ts.return')));
    await tester.pumpAndSettle();
    expect(server.sent('tag_return').single, containsPair('tag_code', '1B18FP0N'));
    expect(message(tester), 'Kód 1B18FPON opravený na 1B18FP0N · 1B18FP0N (UHOLNIK-70) naskladnená späť na B-05-01: 25');
  });

  testWidgets('review v19 V4: a code the server corrected moves the whole tag only after a yes', (tester) async {
    final (server, hub) = await openTagStore(tester);
    await scan(tester, hub, 'B-05-01');
    await scan(tester, hub, 'TG000000O034', ScanSource.manual);         // O typed for 0
    expect(find.text('Nálepka TG0000000034? Naskenoval si TG000000O034'), findsOneWidget);
    expect(server.sent('tag_move'), isEmpty);                           // nothing moves before the answer
    await tester.tap(find.byKey(const Key('ask.no')));
    await tester.pumpAndSettle();
    expect(server.sent('tag_move'), isEmpty);
    expect(message(tester), 'TG000000O034 nie je miesto, nálepka ani artikel'); // #2 A2: "no" = the code as scanned

    await scan(tester, hub, 'TG000000O034', ScanSource.manual);
    await tester.tap(find.byKey(const Key('ask.yes')));                 // a careful question: too early is not taken
    await tester.pumpAndSettle();
    expect(server.sent('tag_move'), isEmpty);
    await tester.pump(const Duration(seconds: 1));
    await tester.tap(find.byKey(const Key('ask.yes')));
    await tester.pumpAndSettle();
    expect(server.sent('tag_move').single, containsPair('tag_code', 'TG0000000034'));
    expect(server.sent('tag_move').single['step_item_id'], 41);
  });

  testWidgets('review v19 V4: a corrected place becomes the target only after a yes', (tester) async {
    final (server, hub) = await openTagStore(tester);
    await scan(tester, hub, 'B-O5-01', ScanSource.manual);              // O typed for 0
    expect(find.text('Miesto B-05-01? Naskenoval si B-O5-01'), findsOneWidget);
    await tester.tap(find.byKey(const Key('ask.no')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('ts.place')), findsNothing);
    expect(message(tester), 'B-O5-01 nie je miesto, nálepka ani artikel'); // #2 A2: "no" = the code as scanned
    await scan(tester, hub, '1127D1LD');
    expect(message(tester), '1127D1LD: najprv naskenuj miesto, kam to ide');
    expect(server.sent('tag_move'), isEmpty);

    await scan(tester, hub, 'B-O5-01', ScanSource.manual);
    await tester.pump(const Duration(seconds: 1));                      // a careful question
    await tester.tap(find.byKey(const Key('ask.yes')));
    await tester.pumpAndSettle();
    expect(prompt(tester), 'Naskenuj veci pre B-05-01 (iné miesto = naskenuj ho)');
    await scan(tester, hub, '1127D1LD');
    expect(server.sent('tag_move').single, containsPair('to_location_id', 102));
  });

  testWidgets('lost answer: retry sends the same step, the tag is listed once', (tester) async {
    final (server, hub) = await openTagStore(tester);
    await scan(tester, hub, 'B-05-01');
    server.loseNextAnswer = true;
    await scan(tester, hub, '1127D1LD');
    expect(find.byKey(const Key('work.retry')), findsOneWidget);
    await scan(tester, hub, '1127D1LE');                                  // scans wait for the answer
    expect(server.sent('tag_move'), hasLength(1));

    await tester.tap(find.byKey(const Key('work.retry')));
    await tester.pumpAndSettle();
    final steps = server.sent('tag_move').toList();
    expect(steps, hasLength(2));
    expect(steps[0]['step_id'], steps[1]['step_id']);
    expect(find.text('Uložené na B-05-01: 1'), findsOneWidget);
    expect(message(tester), '1127D1LD (BRZ-100) uložená na B-05-01');
  });

  for (final seed in [1, 16122026, 883029]) {
    testWidgets('monkey $seed: places, tags, junk and lost answers in any order; every tag ends where scanned last',
        (tester) async {
      final (server, hub) = await openTagStore(tester);
      final rnd = Random(seed);
      const places = ['A-01-02', 'B-05-01', 'NEZARADENE'];
      const tags = ['1127D1LD', '1127D1LE', 'TG0000000034'];
      String? place;
      final where = <String, String>{}; // tag -> place it was last stored on (the model)
      for (var i = 0; i < 120; i++) {
        final roll = rnd.nextInt(10);
        if (roll < 3) {
          place = places[rnd.nextInt(places.length)];
          await scan(tester, hub, rnd.nextBool() ? place : place.toLowerCase());
        } else if (roll < 8) {
          final tag = tags[rnd.nextInt(tags.length)];
          final lose = rnd.nextInt(5) == 0;
          if (lose) server.loseNextAnswer = true;
          await scan(tester, hub, tag);
          server.loseNextAnswer = false;                                  // no step went (no place, already there)
          if (find.byKey(const Key('work.retry')).evaluate().isNotEmpty) {
            await scan(tester, hub, tags[rnd.nextInt(tags.length)]);    // impatient: ignored while waiting
            await tester.tap(find.byKey(const Key('work.retry')));
            await tester.pumpAndSettle();
          }
          if (place != null) where[tag] = place;
        } else {
          await scan(tester, hub, rnd.nextBool() ? 'XYZ-${rnd.nextInt(99)}' : 'https://example.com/x');
        }
        expect(find.byKey(const Key('work.retry')), findsNothing, reason: 'step $i');
        for (final e in where.entries) {
          final at = server.tagParents[e.key] ?? FakeServer.locations[e.key]!['parent_id'];
          expect(FakeServer.locations.entries.firstWhere((l) => l.value['location_id'] == at).key,
              e.value, reason: 'step $i: ${e.key}');
        }
        if (place != null) {
          final n = where.values.where((p) => p == place).length;
          expect(find.text('Uložené na $place: $n'), findsOneWidget, reason: 'step $i');
        }
      }
    });
  }

  testWidgets('put away: a taken-over code is a tag (Z72), not an unknown code', (tester) async {
    final server = FakeServer();
    server.stock.add(FakeServer.stockRow(204, 40, '1127D1LD', 'NEZARADENE', '1.000'));
    final session = newSession(server);
    final hub = ScanHub();
    hub.startKeyboard();
    addTearDown(hub.dispose);
    await session.start();
    await session.connect('http://10.0.0.5:8080', deviceToken);
    await session.login('jano', '1234');
    await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('menu.putaway')));
    await tester.pumpAndSettle();

    await scan(tester, hub, '1127D1LD');
    expect(find.text('Z miesta 1127D1LD'), findsOneWidget);
    await scan(tester, hub, 'A-01-02');
    await tester.tap(find.byKey(const Key('put.whole_tag')));
    await tester.pumpAndSettle();
    expect(server.sent('tag_move').single, containsPair('tag_code', '1127D1LD'));

    await scan(tester, hub, 'NEZARADENE');                               // nothing left there now
    expect(message(tester), 'Na mieste NEZARADENE nič nie je');
  });

  testWidgets('bulk move: the place once, then item codes too — a ramp row asks its count, the second bucket is already '
      'here, a tag row moves whole, a shelf is never taken (21.12., AI review v19 #2 A1)', (tester) async {
    final (server, hub) = await openTagStore(tester);
    server.moveToPlaces = true;
    expect(find.text('Hromadný presun'), findsOneWidget);
    await scan(tester, hub, '8580000000001');                            // an item before the place
    expect(message(tester), 'BRZ-100: najprv naskenuj miesto, kam to ide');

    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');                            // 10 brake pads lie on the ramp: how many?
    expect(message(tester), 'BRZ-100: na rampe 10 ks — koľko ide sem?');
    expect(server.sent('putaway'), isEmpty);
    await tester.enterText(find.byKey(const Key('ts.row_qty')), '11');
    await tester.tap(find.byKey(const Key('ts.move')));
    await tester.pumpAndSettle();
    expect(message(tester), 'Najviac 10 ks — toľko leží na rampe');
    expect(server.sent('putaway'), isEmpty);
    await tester.tap(find.byKey(const Key('ts.not_move')));            // changed the mind: nothing moves
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('ts.row')), findsNothing);
    await scan(tester, hub, '8580000000001');
    await tester.enterText(find.byKey(const Key('ts.row_qty')), '10');
    await tester.tap(find.byKey(const Key('ts.move')));
    await tester.pumpAndSettle();
    final put = server.sent('putaway').single;
    expect(put, containsPair('stock_id', 201));
    expect(put, containsPair('to_location_id', 101));
    expect(num.parse('${put['qty']}'), 10);
    expect(message(tester), 'BRZ-100: 10 ks z RAMPA uložené na A-01-02');
    expect(find.text('Uložené na A-01-02: 1'), findsOneWidget);

    await scan(tester, hub, '8580000000001');                            // the second piece: here already, not taken
    expect(message(tester), 'BRZ-100 už leží na A-01-02');               // from B-05-01
    expect(server.sent('putaway'), hasLength(1));

    await scan(tester, hub, '8580000000099');                            // the filters lie in a tag on the ramp
    expect(server.sent('tag_move').single, containsPair('tag_code', 'TG0000000034'));
    expect(server.sent('tag_move').single['step_item_id'], 41);
    expect(message(tester), 'TG0000000034 (FIL-200) uložená na A-01-02');
    expect(find.text('Uložené na A-01-02: 2'), findsOneWidget);

    await scan(tester, hub, 'A-01-03');                                  // nothing on the ramp: shelves are Presun
    await scan(tester, hub, 'BRZ-100');
    expect(message(tester), startsWith('BRZ-100 leží na regáli (B-05-01, NEZARADENE, A-01-02), nie na rampe'));
    expect(server.sent('putaway'), hasLength(1));
  });

  testWidgets('B4: a warehouse moving only tags here (batch_move = tags) sends items to Presun', (tester) async {
    final (server, hub) = await openTagStore(tester, batchMove: 'tags');
    server.moveToPlaces = true;
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');                            // 10 brake pads on the ramp: not here
    expect(message(tester), 'BRZ-100 je artikel — tu sa presúvajú iba nálepky, artikel presuň v Presune');
    expect(find.byKey(const Key('ts.row')), findsNothing);
    expect(server.sent('putaway'), isEmpty);
    await scan(tester, hub, '1127D1LD');                                  // a tag moves as before
    expect(server.sent('tag_move').single, containsPair('tag_code', '1127D1LD'));
  });

  testWidgets('B4: batch_move = off offers no Batch move in Presun', (tester) async {
    final server = FakeServer()..batchMove = 'off';
    final session = newSession(server);
    final scanner = ScanHub();
    scanner.startKeyboard();
    addTearDown(scanner.dispose);
    await session.start();
    await session.connect('http://10.0.0.5:8080', deviceToken);
    await session.login('jano', '1234');
    await tester.pumpWidget(StowmeshApp(session: session, scanner: scanner));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('menu.putaway')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('put.batch')), findsNothing);
  });

  testWidgets('bulk move: one piece on the ramp moves at once (AI review v19 #2 A1)', (tester) async {
    final (server, hub) = await openTagStore(tester);
    server.stock.firstWhere((s) => s['stock_id'] == 201)['qty'] = '1.000';
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    expect(num.parse('${server.sent('putaway').single['qty']}'), 1);
    expect(message(tester), 'BRZ-100: 1 ks z RAMPA uložené na A-01-02');
  });

  testWidgets('an unknown code is offered as new goods on the place (Dielňa 21.12.)', (tester) async {
    final (server, hub) = await openTagStore(tester, extra: ['capture_new_goods']);
    await scan(tester, hub, 'B-05-01');
    await scan(tester, hub, '651285BE');                                 // a carton's own code nobody knows
    expect(find.text('Kód 651285BE sklad nepozná. Je to nový tovar?'), findsOneWidget);
    await tester.tap(find.byKey(const Key('ask.yes')));
    await tester.pumpAndSettle();
    expect(find.text('651285BE'), findsOneWidget);                       // the code is filled in
    expect(tester.widget<Text>(find.byKey(const Key('ng.place'))).data, 'B-05-01');
  });
}
