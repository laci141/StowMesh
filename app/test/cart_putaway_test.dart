import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'putaway_test.dart' show openPutaway, scan, prompt, message;

/// Directed putaway with a cart (Z91): the ramp onto cart VOZ-01, then the route stop by stop.
void main() {
  testWidgets('cart: load from the ramp, the suggested place, unload, the cart is empty', (tester) async {
    final (server, hub) = await openPutaway(tester);
    await scan(tester, hub, 'VOZ-01');
    expect(find.text('Vozík VOZ-01'), findsOneWidget);
    expect(prompt(tester), 'Naskenuj artikel alebo nálepku z rampy');

    await scan(tester, hub, '8580000000001');
    expect(tester.widget<TextField>(find.byKey(const Key('pcart.qty'))).controller!.text, '10');
    await tester.tap(find.byKey(const Key('pcart.confirm')));
    await tester.pumpAndSettle();
    expect(server.sent('load_cart').single, containsPair('stock_id', 201));
    expect(message(tester), 'Na vozíku 10 ks BRZ-100');
    expect(find.byKey(const Key('pcart.item.40')), findsOneWidget);

    await tester.tap(find.byKey(const Key('pcart.go')));
    await tester.pumpAndSettle();
    expect(find.text('Choď na A-01-02'), findsOneWidget);
    expect(find.text('Leží aj na: B-05-01 (3 ks)'), findsOneWidget);
    await scan(tester, hub, 'A-01-02');
    await tester.tap(find.byKey(const Key('pcart.confirm')));
    await tester.pumpAndSettle();
    final step = server.sent('unload_cart').single;
    expect(step, containsPair('location_id', 101));
    expect(step, containsPair('qty', '10'));
    expect(step.containsKey('reason'), isFalse);
    expect(message(tester), 'Vozík je prázdny — hotovo');
  });

  testWidgets('cart: "Other place" full = marked, the next suggestion; a scanned other place asks why', (tester) async {
    final (server, hub) = await openPutaway(tester);
    await scan(tester, hub, 'VOZ-01');
    await scan(tester, hub, '8580000000001');
    await tester.tap(find.byKey(const Key('pcart.confirm')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('pcart.go')));
    await tester.pumpAndSettle();

    await tester.tap(find.byKey(const Key('pcart.other_place')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('ask.yes')));                    // JE PLNÉ
    await tester.pumpAndSettle();
    expect(server.sent('mark_full').single, containsPair('location_id', 101));
    expect(find.text('Choď na B-05-01'), findsOneWidget);

    await scan(tester, hub, 'A-01-03');                                     // not the suggestion: why?
    expect(find.text('Prečo nie B-05-01?'), findsOneWidget);
    await tester.tap(find.byKey(const Key('ask.no')));                      // INÝ DÔVOD
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('pcart.confirm')));
    await tester.pumpAndSettle();
    final step = server.sent('unload_cart').single;
    expect(step, containsPair('location_id', 108));
    expect(step, containsPair('reason', 'other'));
    expect(server.sent('mark_full'), hasLength(1));
  });
}
