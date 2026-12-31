import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/warehouse_codes.dart';

import 'count_offline_test.dart' show count, openCounting, waitForQueue;
import 'fake_server.dart';
import 'putaway_test.dart' show message, scan;
import 'temp_dir.dart';

void main() {
  testWidgets('B2 chapter 5: with the codes of the warehouse kept on the device a place and a tag are read without '
      'any network and the move goes into the queue; a code it does not keep is "not known without the network"; '
      'back online the move is written once', (tester) async {
    final server = FakeServer()
      ..offline = {'max_steps': 2000, 'max_hours': 8}
      ..warehouseIds = [1]
      ..syncCodes = ['B-05-01', '1127D1LD'];
    server.stock.add(FakeServer.stockRow(204, 40, '1127D1LD', 'NEZARADENE', '1.000'));
    server.stock.add(FakeServer.stockRow(205, 41, '1127D1LE', 'NEZARADENE', '2.000'));
    final session = newSession(server);
    final hub = ScanHub()..startKeyboard();
    addTearDown(hub.dispose);
    await session.start();
    await session.connect('http://10.0.0.5:8080', deviceToken);
    await session.login('jano', '1234');
    await tester.pumpWidget(StowmeshApp(session: session, scanner: hub));
    await tester.pumpAndSettle();
    expect(session.codes.count(1), 2); // synced after the login
    await tester.tap(find.byKey(const Key('menu.putaway')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('put.batch')));
    await tester.pumpAndSettle();

    server.down = true; // no network at all from here
    await scan(tester, hub, 'b-05-01');
    await scan(tester, hub, '1127D1LD');
    expect(session.queue.waiting, 1);
    expect(message(tester), '1127D1LD (BRZ-100) uložená na B-05-01');
    await scan(tester, hub, '1127D1LE'); // a tag the device does not keep
    expect(message(tester), 'Tento kód bez siete nepoznám — počkaj na sieť');
    expect(session.queue.waiting, 1);

    server.down = false;
    await waitForQueue(tester);
    expect(server.sent('tag_move'), hasLength(1));
    expect(server.stock.where((s) => s['place_code'] == 'B-05-01' && s['location_code'] == '1127D1LD'), hasLength(1));
  });

  testWidgets('B2 chapter 5: counting without the network reads an item outside the codes of the place from the codes '
      'of the warehouse; the count goes into the queue', (tester) async {
    final (server, hub, session) = await openCounting(tester);
    server
      ..countCodes = ['TG0000000026']
      ..warehouseIds = [1]
      ..syncCodes = ['8580000000001'];
    await session.refresh(); // the next refresh (home, back to the app) brings the codes
    await tester.pumpAndSettle();
    expect(session.codes.count(1), 1);
    await scan(tester, hub, 'A-01-02');
    server.down = true;
    await scan(tester, hub, '8580000000001');
    await count(tester, '5', 'count.confirm');
    expect(message(tester), 'BRZ-100: 5 ks');
    await scan(tester, hub, '8580000000099');
    expect(message(tester), 'Tento kód bez siete nepoznám — počkaj na sieť');
    expect(session.queue.waiting, 1);
    server.down = false;
    await waitForQueue(tester);
    expect(server.sent('count_scan').map((s) => s['qty']), ['5']);
  });

  test('B2 chapter 5: a sync asks only the parts whose hash changed; the codes survive a new start of the app',
      () async {
    final dir = await Directory.systemTemp.createTemp('codes');
    addTearDown(() => removeTemp(dir));
    final server = FakeServer()..syncCodes = ['A-01-02', 'B-05-01', '8580000000001'];
    final session = newSession(server)..queue.maxSteps = 2000;
    codesDir = () async => dir;
    await session.start();
    await session.connect('http://10.0.0.5:8080', deviceToken);
    await session.login('jano', '1234');
    Future<Map<String, dynamic>> get(String p, Map<String, Object?> q) =>
        session.api!.get(p, token: session.token, query: q);

    final codes = WarehouseCodes()..open('http://10.0.0.5:8080');
    expect(await codes.sync(get, 1), isTrue);
    expect(codes.count(1), 3);
    final first = server.syncAsked.skip(1).expand((b) => b).length; // the parts of the first sync
    expect(codes.read('8580000000001', 1)!.kind, 'item');
    expect(codes.read('B-05-01', 1)!.locationId, isNotNull);
    expect(codes.read('B-05-01', 2), isNull); // another warehouse

    server.syncCodes = ['A-01-02', 'B-05-01']; // the barcode is gone
    server.syncAsked.clear();
    expect(await codes.sync(get, 1), isTrue); // within 5 minutes: the server is not asked
    expect(server.syncAsked, isEmpty);
    expect(await codes.sync(get, 1, force: true), isTrue);
    expect(server.syncAsked.skip(1).expand((b) => b), hasLength(1)); // only the part of the barcode
    expect(first, 3);
    expect(codes.read('8580000000001', 1), isNull);

    final again = WarehouseCodes()..open('http://10.0.0.5:8080'); // a new start: read from the file
    server.down = true;
    expect(await again.sync(get, 1), isFalse);
    expect(again.count(1), 2);
    expect(again.read('A-01-02', 1)!.kind, 'location');
  });
}
