import 'package:flutter/material.dart';

import '../app_scope.dart';
import '../sound.dart';
import '../strings.dart';

/// The person's own sounds and vibration (design/17 V-Z4/Z5): for each cue a list of sounds, a tap chooses one and
/// plays it at once, ▶ only plays. Every change is saved on the server for the person, not for this device.
class SoundSettingsScreen extends StatefulWidget {
  const SoundSettingsScreen({super.key});

  @override
  State<SoundSettingsScreen> createState() => _SoundSettingsScreenState();
}

class _SoundSettingsScreenState extends State<SoundSettingsScreen> {
  SoundPrefs _prefs = Sounds.prefs;
  String? _error;

  Future<void> _set(SoundPrefs prefs) async {
    final app = App.of(context);
    setState(() => _prefs = prefs);
    try {
      await app.session.setSounds(prefs);
      if (mounted) setState(() => _error = null);
    } catch (e) {
      if (mounted) setState(() => _error = app.t('sound.not_saved', {'error': errorText(app.t, e)}));
    }
  }

  void _choose(Cue cue, String? id) {
    if (id != null) Sounds.preview(cue, id, vibrate: _prefs.vibrate);
    if (id != _prefs.of(cue)) _set(_prefs.withSound(cue, id));
  }

  @override
  Widget build(BuildContext context) {
    final t = App.of(context).t;
    return Scaffold(
      appBar: AppBar(title: Text(t('home.settings'))),
      body: ListView(key: const Key('sound.list'), children: [
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 16, 16, 4),
          child: Text(t('sound.title'),
              style: TextStyle(fontSize: 15, fontWeight: FontWeight.w800, color: Theme.of(context).colorScheme.primary)),
        ),
        if (_error != null)
          Material(
            color: Theme.of(context).colorScheme.errorContainer,
            child: Padding(
              padding: const EdgeInsets.all(12),
              child: Text(_error!, key: const Key('sound.error_text'), style: const TextStyle(fontSize: 16)),
            ),
          ),
        for (final cue in Cue.values) _cue(t, cue),
        const Divider(height: 1),
        SwitchListTile(
          key: const Key('sound.vibrate'),
          title: Text(t('sound.vibrate'), style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w700)),
          value: _prefs.vibrate,
          onChanged: (on) {
            if (on) Sounds.vibrateNow(Cue.error);
            _set(_prefs.withVibrate(on));
          },
        ),
      ]),
    );
  }

  String _name(T t, Cue cue, String? id) =>
      id == null ? t('sound.off') : t('sound.option', {'n': soundChoices[cue]!.indexOf(id) + 1});

  Widget _cue(T t, Cue cue) {
    final chosen = _prefs.of(cue);
    return ExpansionTile(
      key: Key('sound.${cue.name}'),
      title: Text(t('sound.${cue.name}'), style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w700)),
      subtitle: Text(_name(t, cue, chosen), key: Key('sound.${cue.name}.chosen'), style: const TextStyle(fontSize: 16)),
      children: [
        if (cue == Cue.error)
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 16),
            child: Text(t('sound.error_always'), style: const TextStyle(fontSize: 15)),
          ),
        if (cue != Cue.error) _option(t, cue, null, chosen),
        for (final id in soundChoices[cue]!) _option(t, cue, id, chosen),
      ],
    );
  }

  Widget _option(T t, Cue cue, String? id, String? chosen) {
    final selected = id == chosen;
    return ListTile(
      key: Key('sound.${cue.name}.${id ?? 'off'}'),
      leading: Icon(selected ? Icons.radio_button_checked : Icons.radio_button_unchecked),
      title: Text(_name(t, cue, id), style: TextStyle(fontSize: 18, fontWeight: selected ? FontWeight.w800 : null)),
      trailing: id == null
          ? null
          : IconButton(
              key: Key('sound.play.$id'),
              tooltip: t('sound.play'),
              icon: const Icon(Icons.play_circle_outline, size: 32),
              onPressed: () => Sounds.preview(cue, id, vibrate: _prefs.vibrate),
            ),
      onTap: () => _choose(cue, id),
    );
  }
}
