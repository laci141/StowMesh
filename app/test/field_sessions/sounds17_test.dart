import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/sound.dart';

import '../fake_server.dart';
import 'field_session.dart';

/// The manager on 17.12.2026 trying the new version and its sounds (records 1217_1051 and 1217_1816): 10:52 the
/// login screen offered the update, "Update" (the app restarted with it); 18:16 the PIN mistyped (a digit taken back,
/// refused), cleared and typed again; Counting and Picking opened, the update installed and offered again; the menu
/// tiles tapped while scrolling; ⋮ → Settings: every sound of every event played, one chosen for each, vibration
/// switched; an order opened and left; later the settings once more and ⋮ → Check for updates.
void main() {
  final played = <String>[];
  setUp(() {
    played.clear();
    Sounds.player = (id) async => played.add(id);
    Sounds.vibrator = (pattern) async {};
    Sounds.prefs = SoundPrefs.defaults;
  });
  tearDown(() {
    Sounds.player = null;
    Sounds.vibrator = null;
  });

  FakeServer pilot() => FakeServer()
    ..strictFilters = true
    ..userCommands = ['pick', 'pick_later', 'pick_short', 'open_parcel', 'close_parcel', 'count_scan', 'tag_move'];

  /// One event's sounds in the settings: open it, play each, choose one (or more, the last one stays).
  Future<void> sounds(FieldSession s, String cue, List<String> play, List<String> choose) async {
    await s.tap('sound.$cue');
    for (final id in play) {
      await s.tap('sound.play.$id');
    }
    for (final id in choose) {
      await s.tap('sound.$cue.$id');
      // the server keeps the choice (choosing the default of today sends nothing: chyba_4 was Zvuk 1 then)
      final saved = (s.server.prefs['sound'] as Map?)?[cue] ?? SoundPrefs.defaults.toJson()[cue];
      expect(saved, id, reason: 'the $cue sound $id was not saved on the server');
    }
    expect(played, containsAll(play), reason: 'a ▶ did not play');
    // closed again by its header (the key of an open tile is the whole tile: its middle is a sound row)
    await s.tap('sound.$cue.chosen');
  }

  testWidgets('17.12. 10:52: update offered on the login screen', (tester) async {
    final s = await FieldSession.start(tester, 'sounds 17.12. 10:52', pilot());
    await s.step('10:52', 'the session ended, the login screen offers the new version, AKTUALIZOVAŤ', () async {
      s.server.session = null;
      s.server.appOffer = {'version': '9.0.0+1', 'sha256': 'aaa111', 'size': s.server.apk.length};
      await s.tap('menu.pick');
      expect(find.byKey(const Key('login.button')), findsOneWidget);
      expect(await s.update(), ['aaa111'], reason: 'the update was not downloaded and checked');
    });
  });

  testWidgets('17.12. 18:16: PIN mistyped, sounds chosen for every event, check for updates', (tester) async {
    final s = await FieldSession.start(tester, 'sounds 17.12. 18:16', pilot());

    await s.step('18:16', 'the session ended; name and PIN on the keypad, a digit taken back, refused', () async {
      s.server.session = null;
      await s.tap('menu.pick');
      await s.tap('login.login');
      await tester.enterText(find.byKey(const Key('login.login')), 'jano');
      await s.tap('login.pin');
      for (final k in ['1', '2', 'back', '4', '5', '6']) {
        await s.tap('login.key.$k');
      }
      await s.tap('login.button');
      expect(find.byKey(const Key('login.error')), findsOneWidget, reason: 'a wrong PIN said nothing');
    });

    await s.step('18:18', 'PIN cleared and typed again → the menu', () async {
      await s.tap('login.key.clear');
      for (final k in ['1', '2', '3', '4']) {
        await s.tap('login.key.$k');
      }
      await s.tap('login.button');
      expect(find.byKey(const Key('menu.pick')), findsOneWidget, reason: 'the right PIN after a wrong one did not log in');
    });

    await s.step('18:18', 'Inventúra opens, back', () async {
      await s.tap('menu.count');
      expect(find.byKey(const Key('menu.count')), findsNothing);
      await s.back();
    });

    await s.step('18:23', 'the new version installed; AKTUALIZOVAŤ offered again, then Vychystávanie, back', () async {
      s.server.appOffer = {'version': '9.0.0+2', 'sha256': 'bbb222', 'size': s.server.apk.length};
      await s.tap('home.menu');
      await s.tap('home.check_update');
      await tester.pumpAndSettle(const Duration(seconds: 10));
      expect(await s.update(), ['bbb222']);
      await s.tap('menu.pick');
      expect(find.byKey(const Key('menu.pick')), findsNothing);
      await s.back();
    });

    await s.step('18:27-18:35', 'tiles touched while scrolling the menu (Vratky, Príjem, Presun, Zaskladnenie), AKTUALIZOVAŤ', () async {
      await tester.drag(find.byType(Scrollable).first, const Offset(0, -300));
      await tester.pumpAndSettle();
      await tester.drag(find.byType(Scrollable).first, const Offset(0, 300));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('menu.pick')), findsOneWidget, reason: 'a scroll opened a screen');
      s.server.appOffer = {'version': '9.0.0+2', 'sha256': 'bbb223', 'size': s.server.apk.length};
      await s.tap('home.menu');
      await s.tap('home.check_update');
      await tester.pumpAndSettle(const Duration(seconds: 10));
      expect(await s.update(), ['bbb223'], reason: 'AKTUALIZOVAŤ at 18:35 did not update');
    });

    await s.step('18:36', '⋮ → Nastavenia: every error sound played, Zvuk 4 chosen', () async {
      await s.tap('home.menu');
      await s.tap('home.settings');
      await sounds(s, 'error', ['chyba_1', 'chyba_2', 'chyba_3', 'chyba_4', 'chyba_5'], ['chyba_4']);
      expect(find.byKey(const Key('sound.error.off')), findsNothing, reason: 'the error sound cannot be off');
    });

    await s.step('18:37', 'scan sound (it was off): all seven played, Zvuk 5 then Zvuk 6', () async {
      await sounds(s, 'ok', ['ok_1', 'ok_2', 'ok_3', 'ok_4', 'ok_5', 'ok_6', 'ok_7'], ['ok_5', 'ok_6']);
    });

    await s.step('18:38', 'order done: all played, Zvuk 5, 4, 6', () async {
      await sounds(s, 'done', ['hotovo_1', 'hotovo_2', 'hotovo_3', 'hotovo_4', 'hotovo_5', 'hotovo_6', 'hotovo_7'],
          ['hotovo_5', 'hotovo_4', 'hotovo_6']);
    });

    await s.step('18:39', 'question: three played, Zvuk 2, vibration switched, Zvuk 1', () async {
      await sounds(s, 'attention', ['pozor_1', 'pozor_2', 'pozor_3'], ['pozor_2']);
      final vibrate = s.server.prefs['sound']['vibrate'] as bool? ?? true;
      await s.tap('sound.vibrate');
      expect(s.server.prefs['sound']['vibrate'], !vibrate, reason: 'the vibration switch was not saved');
      await sounds(s, 'attention', const [], ['pozor_1']);
    });

    await s.step('18:40', 'back to the menu; the sounds stay', () async {
      await s.back();
      expect(find.byKey(const Key('menu.pick')), findsOneWidget);
      expect((Sounds.prefs.error, Sounds.prefs.ok, Sounds.prefs.done, Sounds.prefs.attention),
          ('chyba_4', 'ok_6', 'hotovo_6', 'pozor_1'));
    });

    await s.step('18:41', 'Vychystávanie, an order opened, left (back, back)', () async {
      await s.tap('menu.pick');
      await tester.tap(find.byWidgetPredicate((w) => '${w.key}'.contains("'pick.order.")).first);
      await tester.pumpAndSettle();
      await s.back();
      await s.back();
      expect(find.byKey(const Key('menu.pick')), findsOneWidget);
      expect(s.server.sent('pick'), isEmpty, reason: 'opening an order picked something');
    });

    await s.step('18:51', 'AKTUALIZOVAŤ on the menu once more', () async {
      s.server.appOffer = {'version': '9.0.0+3', 'sha256': 'ccc333', 'size': s.server.apk.length};
      await s.tap('home.menu');
      await s.tap('home.check_update');
      await tester.pumpAndSettle(const Duration(seconds: 10));
      expect(await s.update(), ['ccc333']);
    });

    await s.step('18:53', '⋮ → Nastavenia again: error sound played, order done → Zvuk 2', () async {
      await s.tap('home.menu');
      await s.tap('home.settings');
      await s.tap('sound.error');
      await s.tap('sound.play.chyba_4');
      await s.tap('sound.error.chosen');
      await sounds(s, 'done', ['hotovo_5'], ['hotovo_2']);
      await s.back();
    });

    await s.step('19:04', 'AKTUALIZOVAŤ, then ⋮ → Skontrolovať aktualizácie: nothing newer, it says so', () async {
      s.server.appOffer = {'version': '9.0.0+4', 'sha256': 'ddd444', 'size': s.server.apk.length};
      await s.tap('home.menu');
      await s.tap('home.check_update');
      await tester.pumpAndSettle(const Duration(seconds: 10));
      expect(await s.update(), ['ddd444']);
      s.server.appOffer = null;
      await s.tap('home.menu');
      await s.tap('home.check_update');
      await tester.pump(const Duration(seconds: 1)); // the line shows for 4 s
      expect(find.byKey(const Key('home.update_result')), findsOneWidget, reason: 'the check said nothing');
    });
    expect(s.server.refused, 0, reason: 'the server refused a step: ${s.server.lastRefusal}');
  });
}
