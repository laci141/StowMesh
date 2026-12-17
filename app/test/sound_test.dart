// design/17 V-Z1…V-Z5: sounds of the app, chosen by the person and kept on the server.
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/main.dart';
import 'package:stowmesh_scanner/scan.dart';
import 'package:stowmesh_scanner/sound.dart';
import 'package:stowmesh_scanner/strings.dart';

import 'fake_server.dart';

void main() {
  final played = <String>[];
  final buzzed = <List<int>>[];
  setUp(() {
    played.clear();
    buzzed.clear();
    Sounds.player = (id) async => played.add(id);
    Sounds.vibrator = (pattern) async => buzzed.add(pattern);
    Sounds.prefs = SoundPrefs.defaults;
  });
  tearDown(() {
    Sounds.player = null;
    Sounds.vibrator = null;
  });

  test('prefs from the server: unknown sounds fall back, the error sound is never off', () {
    expect(SoundPrefs.fromJson(null), SoundPrefs.defaults);
    final p = SoundPrefs.fromJson(
        {'error': 'chyba_4', 'ok': 'ok_2', 'done': null, 'attention': 'pozor_9', 'vibrate': false});
    expect((p.error, p.ok, p.done, p.attention, p.vibrate), ('chyba_4', 'ok_2', null, SoundPrefs.defaults.attention, false));
    expect(SoundPrefs.fromJson({'error': null}).error, SoundPrefs.defaults.error);
    expect(SoundPrefs.defaults.withSound(Cue.error, null).error, SoundPrefs.defaults.error);
    expect(SoundPrefs.fromJson(p.toJson()), p);
  });

  test('every sound of the catalogue is an asset of the app', () {
    for (final ids in soundChoices.values) {
      for (final id in ids) {
        expect(File('assets/sounds/$id.ogg').existsSync(), isTrue, reason: id);
      }
    }
  });

  test('a cue plays the chosen sound; an "off" sound stays silent', () {
    Sounds.prefs = const SoundPrefs(error: 'chyba_3', ok: null, done: 'hotovo_5');
    Sounds.cue(Cue.error);
    Sounds.cue(Cue.ok);
    Sounds.cue(Cue.done);
    expect(played, ['chyba_3', 'hotovo_5']);
  });

  testWidgets('the person chooses sounds in the app, they are saved on the server and come back at the next login',
      (tester) async {
    final server = FakeServer();
    final session = newSession(server);
    await session.start();
    await session.connect('http://10.0.0.5:8080', deviceToken);
    await session.login('jano', '1234');
    await tester.pumpWidget(StowmeshApp(session: session, scanner: ScanHub()));
    await tester.pumpAndSettle();
    final sk = T('sk');

    await tester.tap(find.byKey(const Key('home.menu')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('home.settings')));
    await tester.pumpAndSettle();
    expect(find.text(sk('home.settings')), findsOneWidget);
    expect(find.text(sk('sound.title')), findsOneWidget);

    await tester.tap(find.text(sk('sound.error')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('sound.error.off')), findsNothing);       // the error sound cannot be off
    await tester.tap(find.byKey(const Key('sound.error.chyba_3')));        // the default is chyba_4 (the cow)
    await tester.pumpAndSettle();
    expect(played, ['chyba_3']);                                            // heard at once
    expect(buzzed, [Sounds.patterns[Cue.error]]);                           // and felt: vibration is on
    expect(server.prefs['sound']['error'], 'chyba_3');
    expect(Sounds.prefs.error, 'chyba_3');

    await tester.tap(find.byKey(const Key('sound.play.chyba_2')));          // ▶ only plays
    await tester.pumpAndSettle();
    expect(played.last, 'chyba_2');
    expect(server.prefs['sound']['error'], 'chyba_3');

    await tester.tap(find.text(sk('sound.error')));                 // close it, open the scan sound
    await tester.pumpAndSettle();
    await tester.tap(find.text(sk('sound.ok')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('sound.ok.ok_6')));
    await tester.pumpAndSettle();
    await tester.drag(find.byKey(const Key('sound.list')), const Offset(0, -2000));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('sound.vibrate')));
    await tester.pumpAndSettle();
    expect(server.prefs['sound'], {'error': 'chyba_3', 'ok': 'ok_6', 'done': SoundPrefs.defaults.done,
                                   'attention': SoundPrefs.defaults.attention, 'vibrate': false});

    await session.logout();
    await tester.pumpAndSettle();
    expect(Sounds.prefs, SoundPrefs.defaults);                              // the next person on this device
    await session.login('jano', '1234');                                    // same person, any device
    await tester.pumpAndSettle();
    expect((Sounds.prefs.error, Sounds.prefs.ok, Sounds.prefs.vibrate), ('chyba_3', 'ok_6', false));
  });

  testWidgets('the server did not save it: the choice still plays here and the screen says so', (tester) async {
    final server = FakeServer()..prefsDown = true;
    final session = newSession(server);
    await session.start();
    await session.connect('http://10.0.0.5:8080', deviceToken);
    await session.login('jano', '1234');
    await tester.pumpWidget(StowmeshApp(session: session, scanner: ScanHub()));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('home.menu')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('home.settings')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('sound.done')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('sound.done.off')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('sound.error_text')), findsOneWidget);
    expect(Sounds.prefs.done, isNull);
  });
}
