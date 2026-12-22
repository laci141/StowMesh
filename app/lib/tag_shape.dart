/// Code of a tag (sticker on a place or a pallet): TG + 10 digits, or the shape of labels the warehouse prints outside
/// Stowmesh (Z93, `tag_patterns` of /v1/auth/me — e.g. the old workshop code from the date and time).
final tagRe = TagShape();

class TagShape {
  static final _own = RegExp(r'^TG[0-9]{10}$');
  /// Only a code that can be a label is compared with the patterns (the same as _FOREIGN_CODE on the server).
  static final _label = RegExp(r'^[A-Z0-9-]{1,20}$');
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

  /// A maker's EAN/GTIN with a correct check digit is never a foreign label (review v19 H2: the workshop shape matched
  /// every fourth EAN-8).
  bool hasMatch(String code) =>
      _own.hasMatch(code) ||
      (_label.hasMatch(code) && !gtinValid(code) && _foreign.any((r) => r.hasMatch(code)));
}

/// EAN-8, UPC-A, EAN-13 or GTIN-14 with a correct GS1 check digit (the same rule as core.gtin_valid on the server).
bool gtinValid(String s) {
  if (![8, 12, 13, 14].contains(s.length) || !RegExp(r'^[0-9]+$').hasMatch(s)) return false;
  var total = 0;
  for (var i = 0; i < s.length - 1; i++) {
    final d = s.codeUnitAt(s.length - 2 - i) - 48;
    total += i.isEven ? 3 * d : d;
  }
  return (10 - total % 10) % 10 == s.codeUnitAt(s.length - 1) - 48;
}
