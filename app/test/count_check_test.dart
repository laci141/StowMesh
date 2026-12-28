import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'count_test.dart' show openCounting, scan, tap, message;
import 'review_helpers.dart' show key, typeOnKeypad;

/// Z81: counting with a check. The old WMS silently added a second entry (2 + 3 = 5) when the
/// counter meant to correct it; here a second entry asks "add or correct", and on "Place counted" first the items
/// nobody entered are decided (not found / skip for now), then totals that do not match are counted once more, blind.
void main() {
  testWidgets('second entry asks add or correct; not found; mismatch counted once more, blind', (tester) async {
    final (server, hub) = await openCounting(tester);
    server.countCheck = true;
    await scan(tester, hub, 'A-01-02');
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '2');
    await key(tester, LogicalKeyboardKey.enter);                            // first entry: Enter confirms
    expect(server.sent('count_scan').single['mode'], 'set');

    await scan(tester, hub, '8580000000001');                               // the same box found again
    expect(find.byKey(const Key('count.add_or_set')), findsOneWidget);
    expect(find.byKey(const Key('count.confirm')), findsNothing);
    await typeOnKeypad(tester, '3');
    await key(tester, LogicalKeyboardKey.enter);                            // Enter does not add silently
    expect(server.sent('count_scan'), hasLength(1));
    expect(message(tester), 'Už zadané — vyber Pripočítať alebo Opraviť na');
    await tap(tester, 'count.add');                                         // the mistake of the old WMS: 2 + 3
    expect(server.sent('count_scan').last['mode'], 'add');

    await tap(tester, 'count.finish');                                      // step 1: the tag nobody entered
    expect(server.sent('finish_location'), isEmpty);
    expect(message(tester), startsWith('Nespočítané artikle: 1.'));
    await tap(tester, 'count.not_found.TG0000000026');
    final nf = server.sent('count_scan').last;
    expect((nf['mode'], nf['qty'], nf['tag_code']), ('not_found', '0', 'TG0000000026'));
    expect(nf['step_item_id'], isNotNull);                                  // review v22 A5

    // decided: finishing goes on by itself and stops at the total that does not match (5, the system has 3)
    expect(server.sent('finish_location'), hasLength(1));
    expect(message(tester), startsWith('Počet nesedí so stavom: '));
    expect(find.byKey(const Key('count.check.40')), findsOneWidget);
    expect(find.text('5 ks'), findsNothing);                                // blind: the first total is hidden
    await tap(tester, 'count.check.40');
    expect(find.byKey(const Key('count.check_note')), findsOneWidget);
    expect(find.byKey(const Key('count.so_far')), findsNothing);
    await typeOnKeypad(tester, '3');
    await key(tester, LogicalKeyboardKey.enter);                            // the check count: Enter confirms it
    final check = server.sent('count_scan').last;
    expect((check['mode'], check['qty'], check.containsKey('from_qty')), ('check', '3', false));

    expect(server.sent('finish_location'), hasLength(2));                   // checked: finished by itself
    expect(message(tester), 'Miesto A-01-02 je spočítané');
  });

  testWidgets('skip for now; three different numbers leave the item to someone else', (tester) async {
    final (server, hub) = await openCounting(tester);
    server.countCheck = true;
    await tap(tester, 'count.row.302');
    await scan(tester, hub, 'B-05-01');
    await scan(tester, hub, '8580000000001');
    await typeOnKeypad(tester, '4');
    await tap(tester, 'count.confirm');

    await tap(tester, 'count.finish');
    await tap(tester, 'count.skip.TG0000000026');
    expect(server.sent('finish_location').single, containsPair('partial', true));
    expect(message(tester), startsWith('Počet nesedí so stavom: '));
    await tap(tester, 'count.check.40');
    await typeOnKeypad(tester, '6');                                        // 4, then 6, the system has 3
    await tap(tester, 'count.check_btn');
    expect(server.sent('finish_location').last, containsPair('partial', true));
    expect(message(tester), 'Miesto B-05-01 uzavreté. Neisté: BRZ-100 — prepočíta ich niekto iný');
  });
}
