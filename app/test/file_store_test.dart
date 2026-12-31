import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/file_store.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/step_queue.dart';
import 'package:stowmesh_scanner/steps.dart';

import 'fake_server.dart';
import 'temp_dir.dart';

/// Review v21 A19: the steps not sent yet are kept in files - written, flushed and renamed, and a failure is known. The
/// secure storage of the device writes later on its own and never says that it failed.
const url = 'https://example.invalid';

WorkStep carry([int to = 102]) => WorkStep('tag_move', {'tag_code': 'TG0000000034', 'to_location_id': to});

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  late Directory dir;
  final real = stepFilesDir;

  setUp(() {
    dir = Directory.systemTemp.createTempSync('sm_steps');
    stepFilesDir = () async => Directory('${dir.path}${Platform.pathSeparator}steps');
  });
  tearDown(() {
    stepFilesDir = real;
    removeTemp(dir);
  });

  List<File> files() {
    final d = Directory('${dir.path}${Platform.pathSeparator}steps');
    return d.existsSync() ? d.listSync().whereType<File>().toList() : [];
  }

  Future<Session> loggedIn(FakeServer server, Store store) async {
    final s = newSession(server, store);
    await s.connect(url, deviceToken);
    await s.login('jano', '1234');
    return s;
  }

  FakeServer serverOf() => FakeServer()..offline = {'max_steps': 2000, 'max_hours': 8};

  test('a step without network is in a file and goes after a restart; nothing of it is in the secure storage', () async {
    final server = serverOf(), secure = MemoryStore(), step = carry();
    final s = await loggedIn(server, FileStore(secure));
    server.down = true;
    s.queue.online = false;
    expect(await s.queue.add(step, 'tag:TG0000000034'), isTrue);
    expect(secure.values.keys.where((k) => k.startsWith('queue|') || k == 'draft_keys'), isEmpty);
    expect(secure.values.keys, containsAll(['server', 'device_token', 'session_token'])); // the tokens stay there
    s.queue.close();
    server.down = false;
    final again = newSession(server, FileStore(secure));
    await again.start();
    await again.flushQueue();
    expect(server.commands.map((c) => c['step_id']), [step.id]);
    expect(files().where((f) => f.path.endsWith('.tmp')), isEmpty);
    expect(await FileStore(secure).read(StepQueue.keyOf(url, 5)), isNull);
  });

  test('the steps an older version of the app left in the secure storage move to files, none lost and none twice', () async {
    final server = serverOf(), secure = MemoryStore(), queued = carry(), apart = carry(103);
    final old = await loggedIn(server, secure);
    server.down = true;
    old.queue.online = false;
    await old.queue.add(queued, 'tag:TG0000000034');
    old.unsent = UnsentStep(apart, 5);
    await old.saveDraft('issue', {'lines': [1]});
    old.queue.close();
    final s = newSession(server, FileStore(secure)); // the app was updated without network
    await s.start();
    expect((s.queue.steps.single.step.id, s.unsent?.step.id), (queued.id, apart.id));
    expect(await s.readDraft('issue'), {'lines': [1]});
    expect(secure.values.keys.where((k) => k.contains('|') || k == 'draft_keys'), isEmpty);
    server.down = false;
    await s.retryUnsent();
    expect(server.commands.map((c) => c['step_id']), [queued.id, apart.id]);
    await s.readDraft('issue'); // after the writes on the way
    final again = newSession(server, FileStore(secure));
    await again.start();
    expect((again.queue.length, again.unsent), (0, null));
  });

  test('a device that cannot write says so: the step is not in the queue, it goes online; the work does not stop', () async {
    final server = serverOf(), secure = MemoryStore(), step = carry();
    final s = await loggedIn(server, FileStore(secure));
    File('${dir.path}${Platform.pathSeparator}full').writeAsStringSync('');
    stepFilesDir = () async => Directory('${dir.path}${Platform.pathSeparator}full'); // no directory can be there
    s.queue.online = false;
    expect(await s.queue.add(step, 'tag:TG0000000034'), isFalse);
    expect(s.queue.length, 0);
    s.unsent = UnsentStep(step, 5);
    await s.saveDraft('issue', {'lines': [1]});
    await s.retryUnsent();
    expect(server.commands.map((c) => c['step_id']), [step.id]);
    await s.disconnect();
    expect(s.stage, Stage.disconnected);
  });

  test('older steps stay in the secure storage while the device cannot write, and are read from there', () async {
    final secure = MemoryStore(), key = StepQueue.keyOf(url, 5);
    secure.values[key] = '[]';
    File('${dir.path}${Platform.pathSeparator}full').writeAsStringSync('');
    stepFilesDir = () async => Directory('${dir.path}${Platform.pathSeparator}full');
    expect(await FileStore(secure).read(key), '[]');
    expect(secure.values[key], '[]');
  });

  test('a damaged file is put aside and its whole steps go on', () async {
    final server = serverOf(), secure = MemoryStore(), step = carry();
    final s = await loggedIn(server, FileStore(secure));
    server.commandsDown = true;
    s.queue.online = false;
    await s.queue.add(step, 'tag:1');
    await s.queue.add(carry(103), 'tag:2');
    s.queue.close();
    final f = files().firstWhere((f) => f.readAsStringSync().startsWith('[{"step"'));
    final bytes = f.readAsBytesSync();
    f.writeAsBytesSync([...bytes.take(bytes.length - 30), 0xC3, 0x28]); // cut in the middle of a letter
    final again = newSession(server, FileStore(secure));
    await again.start();
    expect((again.notice?.$1, again.queue.steps.single.step.id), ('queue_broken', step.id));
    final kept = [for (final f in files()) utf8.decode(base64Url.decode(base64Url.normalize(f.uri.pathSegments.last)))];
    expect(kept.where((k) => k.startsWith('broken_queue|')), hasLength(1));
    again.queue.close();
  });

  test('the device goes off in the middle of a write: the record is the old one, whole', () async {
    const key = 'queue|inst:aaa|5', before = '["before"]';
    await FileStore(MemoryStore()).write(key, before);
    await IOOverrides.runZoned(() async {
      await expectLater(FileStore(MemoryStore()).write(key, '["after, a longer one"]'), throwsA(isA<FileSystemException>()));
    }, createFile: (path) => _Cut(path));
    expect(await FileStore(MemoryStore()).read(key), before);
    await FileStore(MemoryStore()).write(key, '["after"]'); // what was left of it does not stand in the way
    expect(await FileStore(MemoryStore()).read(key), '["after"]');
  });
}

/// A file whose write ends in the middle.
class _Cut implements File {
  _Cut(this.path);

  @override
  final String path;
  File get _real => Zone.root.run(() => File(path));

  @override
  Directory get parent => _real.parent;
  @override
  bool existsSync() => _real.existsSync();
  @override
  Future<Uint8List> readAsBytes() => _real.readAsBytes();
  @override
  Future<File> rename(String newPath) => _real.rename(newPath);
  @override
  Future<FileSystemEntity> delete({bool recursive = false}) => _real.delete(recursive: recursive);
  @override
  Future<File> writeAsString(String contents, {FileMode mode = FileMode.write, Encoding encoding = utf8, bool flush = false}) async {
    _real.writeAsStringSync(contents.substring(0, contents.length ~/ 2));
    throw FileSystemException('off', path);
  }

  @override
  dynamic noSuchMethod(Invocation invocation) => super.noSuchMethod(invocation);
}
