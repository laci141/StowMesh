import 'package:audioplayers/audioplayers.dart';
import 'package:flutter/services.dart';

import 'ui_log.dart';

/// What the app tells by sound (design/17 V-Z1…V-Z4): a refused scan or step, an accepted one, a finished document,
/// a question that needs an answer.
enum Cue { error, ok, done, attention }

/// The sounds to choose from for each cue (`assets/sounds/<id>.ogg`, made by tool/sounds.py from the ElevenLabs
/// downloads). The settings screen shows them as "Sound 1", "Sound 2", … in this order.
const soundChoices = <Cue, List<String>>{
  Cue.error: ['chyba_1', 'chyba_2', 'chyba_3', 'chyba_4', 'chyba_5'],
  Cue.ok: ['ok_1', 'ok_2', 'ok_3', 'ok_4', 'ok_5', 'ok_6', 'ok_7'],
  Cue.done: ['hotovo_1', 'hotovo_2', 'hotovo_3', 'hotovo_4', 'hotovo_5', 'hotovo_6', 'hotovo_7'],
  Cue.attention: ['pozor_1', 'pozor_2', 'pozor_3'],
};

/// The person's own sound settings; they are kept on the server and follow the person to every device (V-Z5).
/// A sound null = off; the error sound cannot be off (V-Z1).
class SoundPrefs {
  /// Defaults chosen by Peter 17.12.2026: error 4 (the cow), done 5, question 2, accepted scan off.
  const SoundPrefs(
      {this.error = 'chyba_4', this.ok, this.done = 'hotovo_5', this.attention = 'pozor_2', this.vibrate = true});

  /// Before the person chose anything (and after logout).
  static const defaults = SoundPrefs();

  final String error;
  final String? ok;
  final String? done;
  final String? attention;
  final bool vibrate;

  String? of(Cue cue) => switch (cue) {
        Cue.error => error,
        Cue.ok => ok,
        Cue.done => done,
        Cue.attention => attention,
      };

  /// The same with another sound for [cue] (null = off; ignored for the error sound).
  SoundPrefs withSound(Cue cue, String? id) => SoundPrefs(
        error: cue == Cue.error ? (id ?? error) : error,
        ok: cue == Cue.ok ? id : ok,
        done: cue == Cue.done ? id : done,
        attention: cue == Cue.attention ? id : attention,
        vibrate: vibrate,
      );

  SoundPrefs withVibrate(bool on) => SoundPrefs(error: error, ok: ok, done: done, attention: attention, vibrate: on);

  /// From the server; a sound this app does not know (a newer app chose it) falls back to the default.
  static SoundPrefs fromJson(Object? j) {
    if (j is! Map) return defaults;
    String? pick(Cue cue, String? fallback) {
      final id = j[cue.name];
      if (!j.containsKey(cue.name)) return fallback;
      return id is String && soundChoices[cue]!.contains(id) ? id : (id == null ? null : fallback);
    }

    return SoundPrefs(
      error: pick(Cue.error, defaults.error) ?? defaults.error,
      ok: pick(Cue.ok, defaults.ok),
      done: pick(Cue.done, defaults.done),
      attention: pick(Cue.attention, defaults.attention),
      vibrate: j['vibrate'] is bool ? j['vibrate'] as bool : defaults.vibrate,
    );
  }

  Map<String, Object?> toJson() =>
      {'error': error, 'ok': ok, 'done': done, 'attention': attention, 'vibrate': vibrate};

  @override
  bool operator ==(Object other) =>
      other is SoundPrefs && other.error == error && other.ok == ok && other.done == done &&
      other.attention == attention && other.vibrate == vibrate;

  @override
  int get hashCode => Object.hash(error, ok, done, attention, vibrate);
}

/// Plays the cues by the settings of the logged-in person. Silent until [useDevice] (main): the widget tests have
/// no audio plugin; they set [player] to see what would sound.
class Sounds {
  static SoundPrefs prefs = SoundPrefs.defaults;

  /// Plays one sound by its id; null = silent.
  static Future<void> Function(String id)? player;

  /// Vibrates by a pattern (ms: on, off, on, …); null = no vibration (widget tests).
  static Future<void> Function(List<int> pattern)? vibrator;

  /// Error = two long buzzes, accepted scan = a tick, done and question = one clear buzz.
  static const patterns = <Cue, List<int>>{
    Cue.error: [250, 120, 250],
    Cue.ok: [40],
    Cue.done: [180],
    Cue.attention: [180],
  };

  static final _players = <Cue, AudioPlayer>{};

  /// Real playback on the device: low latency (Android SoundPool), mixed with other sound, never taking the audio
  /// focus away from anything else.
  static void useDevice() {
    AudioPlayer.global.setAudioContext(AudioContextConfig(focus: AudioContextConfigFocus.mixWithOthers).build());
    player = _playOnDevice;
    vibrator = _vibrateOnDevice;
  }

  /// The Android vibrator itself: HapticFeedback follows the system "vibrate on touch" switch, which is off on many
  /// readers, so the person would feel nothing although vibration is on in the app.
  static Future<void> _vibrateOnDevice(List<int> pattern) async {
    try {
      await const MethodChannel('org.stowmesh.scanner/device').invokeMethod('vibrate', {'pattern': pattern});
    } catch (e) {
      uiLog.add('msg', {'level': 'vibrate_failed', 'error': '$e'});
      HapticFeedback.heavyImpact();
    }
  }

  static void _vibrate(List<int> pattern) => vibrator?.call(pattern);

  static Future<void> _playOnDevice(String id) async {
    final cue = Cue.values.firstWhere((c) => soundChoices[c]!.contains(id));
    var p = _players[cue];
    if (p == null) {
      p = _players[cue] = AudioPlayer();
      await p.setPlayerMode(PlayerMode.lowLatency);
      await p.setReleaseMode(ReleaseMode.stop); // stays loaded for the next scan
    }
    await p.stop();
    await p.play(AssetSource('sounds/$id.ogg'));
  }

  /// The cue as the person set it: its sound (if not off) and a buzz (if vibration is on).
  static void cue(Cue cue) {
    final id = prefs.of(cue);
    if (id != null) play(id);
    if (prefs.vibrate) _vibrate(patterns[cue]!);
  }

  /// The settings screen: one sound of [cue] as it will sound at work, with the buzz if vibration is on.
  static void preview(Cue cue, String id, {required bool vibrate}) {
    play(id);
    if (vibrate) _vibrate(patterns[cue]!);
  }

  /// One buzz of [cue] (the settings screen when vibration is switched on).
  static void vibrateNow(Cue cue) => _vibrate(patterns[cue]!);

  /// A buzz without a sound (busy input, an orange warning) — only if vibration is on.
  static void buzz() {
    if (prefs.vibrate) _vibrate(patterns[Cue.done]!);
  }

  /// One sound now (the settings screen plays the one just chosen). A sound that does not play is no reason to
  /// stop the work: it is only written to the record of the app use.
  static Future<void> play(String id) async {
    final p = player;
    if (p == null) return;
    try {
      await p(id);
    } catch (e) {
      uiLog.add('msg', {'level': 'sound_failed', 'sound': id, 'error': '$e'});
    }
  }
}
