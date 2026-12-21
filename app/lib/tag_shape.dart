/// Code of a tag (sticker on a place or a pallet): TG + 10 digits, or the shape of labels the warehouse prints outside
/// Stowmesh (Z93, `tag_patterns` of /v1/auth/me — e.g. the old workshop code from the date and time).
final tagRe = TagShape();

class TagShape {
  static final _own = RegExp(r'^TG[0-9]{10}$');
  List<RegExp> _foreign = const [];

  /// Set at login from the server; an invalid pattern is left out.
  set foreign(List<String> patterns) => _foreign = [
        for (final p in patterns)
          if (_valid(p)) RegExp('^(?:$p)\$'),
      ];

  static bool _valid(String p) {
    try {
      RegExp(p);
      return p.isNotEmpty;
    } on FormatException {
      return false;
    }
  }

  bool hasMatch(String code) => _own.hasMatch(code) || _foreign.any((r) => r.hasMatch(code));
}
