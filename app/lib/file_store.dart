import 'dart:convert';
import 'dart:io';

import 'package:path_provider/path_provider.dart';

import 'session.dart' show Store;

/// Where the steps are kept (tests: a temporary directory).
Future<Directory> Function() stepFilesDir =
    () async => Directory('${(await getApplicationSupportDirectory()).path}${Platform.pathSeparator}steps');

/// Review v21 A19: the steps not sent yet and the collected lines in files, everything else in [secure]. The secure
/// storage writes later on its own and never says that it failed (a full device), so "kept" could be untrue; a file is
/// written aside, flushed to the disk and renamed, and a failure reaches the caller, who then does not go on as if the
/// step was kept. A record an older version of the app left in [secure] moves here when it is first read.
class FileStore implements Store {
  FileStore(this.secure);

  final Store secure;

  static bool _inFile(String key) =>
      key == 'draft_keys' || const ['queue|', 'unsent|', 'draft|', 'broken_', 'untold|'].any(key.startsWith);

  Future<File> _file(String key) async => File('${(await stepFilesDir()).path}${Platform.pathSeparator}'
      '${base64Url.encode(utf8.encode(key)).replaceAll('=', '')}');

  final _moved = <String>{}; // nothing of these keys is in [secure]

  @override
  Future<String?> read(String key) async {
    if (!_inFile(key)) return secure.read(key);
    final f = await _file(key);
    // a damaged byte must not stop the login: the queue puts a damaged record aside and says so
    if (f.existsSync()) return utf8.decode(await f.readAsBytes(), allowMalformed: true);
    if (_moved.contains(key)) return null;
    final old = await secure.read(key);
    if (old != null) {
      try {
        await _write(f, old);
      } on FileSystemException {
        return old; // a full device: it stays where it is, the next read tries again
      }
      await secure.write(key, null);
    }
    _moved.add(key);
    return old;
  }

  @override
  Future<void> write(String key, String? value) async {
    if (!_inFile(key)) return secure.write(key, value);
    final f = await _file(key);
    if (value != null) await _write(f, value);
    if (_moved.add(key)) await secure.write(key, null); // first, or the older record would come back
    if (value == null && f.existsSync()) await f.delete();
  }

  static Future<void> _write(File f, String text) async {
    await f.parent.create(recursive: true);
    final tmp = File('${f.path}.tmp');
    await tmp.writeAsString(text, flush: true);
    await tmp.rename(f.path);
  }
}
