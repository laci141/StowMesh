import 'dart:convert';
import 'dart:io';

import 'package:http/http.dart' as http;

import 'ui_log.dart';
import 'version.dart';

/// Language the app asks the server to write its messages in (Accept-Language); the app sets it to its own language.
String? apiLanguage;

/// B2 offline (design 20, 4.3): how far the clock of the server is ahead of the clock of this device, learnt from the
/// Date header of every answer. A step carries the time of its scan on the server's clock ([serverNow]), so a step the
/// queue sends late is compared with the movements of the right moment even on a device whose clock is wrong.
Duration serverClockOffset = Duration.zero;

/// Told each offset learnt: the session keeps it on the device, so a restart without network does not go back to the
/// wrong clock (review v20 A20).
void Function(Duration offset)? onServerClock;

/// Now on the clock of the server (the device's clock corrected by [serverClockOffset]).
DateTime serverNow() => DateTime.now().toUtc().add(serverClockOffset);

/// A Date header is whole seconds: its middle is taken, and a difference within 2 s is no difference.
void learnServerClock(String? date, DateTime received) {
  if (date == null) return;
  final DateTime server;
  try {
    server = HttpDate.parse(date).add(const Duration(milliseconds: 500));
  } on FormatException {
    return;
  } on HttpException {
    return;
  }
  final d = server.difference(received.toUtc());
  serverClockOffset = d.abs() < const Duration(seconds: 2) ? Duration.zero : d;
  onServerClock?.call(serverClockOffset);
}

/// Error from the server ({"error": code, "message": text, "lang": language of the text}) or from the network
/// (status 0). [lang] is null when the server did not say (servers before 0.2.0+37 wrote Slovak only).
class ApiException implements Exception {
  ApiException(this.status, this.code, this.message, [this.data, this.lang]);

  final int status;
  final String code;
  final String message;
  final Object? data;
  final String? lang;

  bool get isNetwork => status == 0;

  /// No answer from the server itself (network, a proxy's 502/503/504) or any other 5xx — the server or its database
  /// may have failed after writing (review v16 A9, v20 A6), that is no refusal: the step may already be written, so it
  /// is sent again with the same id, never as a new step. A success status with a body that is not a readable JSON
  /// object is no answer either (an empty or cut 200 from a proxy after the write, review v17 V6). Nor is any status
  /// without the error of the API ('http_…'): a proxy or the login page of a Wi-Fi said it, not the server (review v21
  /// A17) - only a body too large (413) is refused on the way each time.
  bool get isUnanswered =>
      isNetwork || status >= 500 || (status >= 200 && status < 300) || (code.startsWith('http_') && status != 413);

  /// The server itself says the session is over.
  bool get isLoggedOut => status == 401 && !isUnanswered;

  @override
  String toString() => 'ApiException($status $code: $message)';
}

/// Thin client of the Stowmesh HTTP API (/v1). Every call carries one bearer token:
/// the device token (only for login) or the session token.
class ApiClient {
  ApiClient(String baseUrl, {http.Client? client, this.timeout = const Duration(seconds: 15)})
      : baseUrl = normalizeBaseUrl(baseUrl),
        _http = client ?? http.Client();

  final String baseUrl;
  final Duration timeout;

  /// "steps;seconds": how many steps wait on the device and how old the oldest one is, told with each call so the
  /// office sees them (Z102); null = not known (nobody logged in).
  String? Function()? queueReport;

  /// The installation whose data the screens and the queue hold (Z107): a server with another one refuses the call before
  /// it writes anything (review v22 A9); null = nobody logged in, or a server before it.
  String? installation;
  final http.Client _http;

  static String normalizeBaseUrl(String url) {
    var u = url.trim();
    if (!u.contains('://')) u = 'https://$u'; // plain http only when written out (the app warns about it)
    while (u.endsWith('/')) {
      u = u.substring(0, u.length - 1);
    }
    return u;
  }

  /// Plain http in any letter case (`HTTP://` too): the scheme of a parsed URI is lower case.
  static bool isPlainHttp(String url) => Uri.tryParse(normalizeBaseUrl(url))?.scheme == 'http';

  Uri uri(String path, [Map<String, Object?>? query]) {
    final q = <String, Object>{ // a list = the parameter repeated (?status=a&status=b)
      for (final e in (query ?? const {}).entries)
        if (e.value is List) e.key: [for (final v in e.value as List) '$v'] else if (e.value != null) e.key: '${e.value}',
    };
    return Uri.parse('$baseUrl$path').replace(queryParameters: q.isEmpty ? null : q);
  }

  Future<Map<String, dynamic>> get(String path, {required String token, Map<String, Object?>? query}) {
    final u = uri(path, query);
    return _send('GET', u, null, () => _http.get(u, headers: _headers(token)));
  }

  Future<Map<String, dynamic>> post(String path, {required String token, Map<String, Object?>? body}) {
    final u = uri(path);
    return _send('POST', u, body, () => _http.post(u, headers: _headers(token), body: jsonEncode(body ?? const {})));
  }

  Future<Map<String, dynamic>> put(String path, {required String token, Map<String, Object?>? body}) {
    final u = uri(path);
    return _send('PUT', u, body, () => _http.put(u, headers: _headers(token), body: jsonEncode(body ?? const {})));
  }

  /// Raw bytes of a small file (an item photo, V-K6).
  Future<List<int>> bytes(String path, {required String token}) async {
    final u = uri(path);
    final http.Response r;
    try {
      r = await _http.get(u, headers: {'Authorization': 'Bearer $token', 'User-Agent': appUserAgent}).timeout(timeout);
    } catch (e) {
      throw ApiException(0, 'network', '$e');
    }
    if (r.statusCode != 200) throw ApiException(r.statusCode, 'http_${r.statusCode}', 'HTTP ${r.statusCode}');
    return r.bodyBytes;
  }

  /// A file (the new APK) streamed to [to]; [onProgress] gets bytes received and the total (0 = unknown).
  Future<void> download(String path,
      {required String token, required File to, void Function(int got, int total)? onProgress}) async {
    final req = http.Request('GET', uri(path))
      ..headers.addAll({'Authorization': 'Bearer $token', 'User-Agent': appUserAgent});
    final http.StreamedResponse r;
    try {
      r = await _http.send(req).timeout(timeout);
    } catch (e) {
      throw ApiException(0, 'network', '$e');
    }
    if (r.statusCode != 200) {
      await r.stream.drain<void>();
      throw ApiException(r.statusCode, 'http_${r.statusCode}', 'HTTP ${r.statusCode}');
    }
    final sink = to.openWrite();
    var got = 0;
    try {
      await for (final chunk in r.stream.timeout(const Duration(seconds: 60))) {
        sink.add(chunk);
        got += chunk.length;
        onProgress?.call(got, r.contentLength ?? 0);
      }
    } catch (e) {
      throw ApiException(0, 'network', '$e');
    } finally {
      await sink.close();
    }
  }

  Map<String, String> _headers(String token) => {
        'Authorization': 'Bearer $token',
        'Content-Type': 'application/json',
        'Accept': 'application/json',
        'Accept-Language': ?apiLanguage,
        'User-Agent': appUserAgent,
        'X-Stowmesh-Queue': ?queueReport?.call(),
        'X-Stowmesh-Installation': ?installation,
      };

  /// Every call goes to the record of the app use ([uiLog]) with its time and result.
  Future<Map<String, dynamic>> _send(String method, Uri u, Object? body, Future<http.Response> Function() call) async {
    final watch = Stopwatch()..start();
    try {
      final (status, r) = await _call(call);
      uiLog.api(method, u, body, status, watch.elapsedMilliseconds);
      return r;
    } on ApiException catch (e) {
      uiLog.api(method, u, body, e.status, watch.elapsedMilliseconds, e);
      rethrow;
    }
  }

  Future<(int, Map<String, dynamic>)> _call(Future<http.Response> Function() call) async {
    final http.Response r;
    try {
      r = await call().timeout(timeout);
    } catch (e) {
      // the platform forbids plain http (Android without cleartext permission): nothing was sent, not a network fault
      if ('$e'.contains('Insecure HTTP is not allowed')) throw ApiException(0, 'insecure_http', '$e');
      throw ApiException(0, 'network', '$e');
    }
    learnServerClock(r.headers['date'], DateTime.now());
    Object? body;
    try {
      body = r.body.isEmpty ? null : jsonDecode(utf8.decode(r.bodyBytes));
    } on FormatException {
      body = null;
    }
    if (r.statusCode >= 200 && r.statusCode < 300 && body is Map<String, dynamic>) {
      return (r.statusCode, body);
    }
    if (body is Map<String, dynamic> && body['error'] is String) {
      throw ApiException(r.statusCode, body['error'] as String, '${body['message'] ?? ''}',
          body['data'] ?? body['fields'], body['lang'] is String ? body['lang'] as String : null);
    }
    throw ApiException(r.statusCode, 'http_${r.statusCode}', 'HTTP ${r.statusCode}');
  }

  void close() => _http.close();
}
