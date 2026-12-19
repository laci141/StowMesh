// Stowmesh – app theme (Material 3)
//
// Source: the Stowmesh design system (canvas „Stowmesh – new app design
// for warehouse workers“, page Design system). The values here and on the canvas must
// match – when changing one, update both.
//
// Requirements: Flutter 3.32 or newer (Dart 3), Flutter SDK only.
//
// Fonts:
//   * Roboto – the Android system font, no need to bundle it.
//   * Roboto Mono – for codes (location, item, document, SSCC). Apache 2.0.
//     Download RobotoMono-Medium.ttf and RobotoMono-Bold.ttf from
//     https://github.com/googlefonts/RobotoMono and add them to pubspec.yaml:
//
//       flutter:
//         fonts:
//           - family: RobotoMono
//             fonts:
//               - asset: assets/fonts/RobotoMono-Medium.ttf
//                 weight: 500
//               - asset: assets/fonts/RobotoMono-Bold.ttf
//                 weight: 700
//
// Icons: Material Symbols via the material_symbols_icons package (Apache 2.0).
//
// Usage:
//
//   MaterialApp(
//     theme: StowTheme.light(),
//     darkTheme: StowTheme.dark(),
//     themeMode: ThemeMode.light, // light is the default; dark is optional
//   );
//
//   final c = context.stowColors;   // step and state colors
//   final t = context.stowText;     // large type: location, quantity, scan target
//
// Rules the theme does not enforce and widgets must follow:
//   * There is only one FilledButton on a screen (the main action), always at the bottom
//     in a SafeArea, full width. In a Row, wrap it in Expanded.
//   * A disabled main button is never hidden (onPressed: null).
//   * A scan never waits for TextField focus – a global listener reads it.

import 'package:flutter/material.dart';

// ---------------------------------------------------------------------------
// Palette (raw values). In widgets use ColorScheme and StowColors,
// not these constants directly.
// ---------------------------------------------------------------------------

abstract final class StowPalette {
  // Light theme – surfaces and text
  static const ground = Color(0xFFEEF0EC); // screen background
  static const white = Color(0xFFFFFFFF); // cards, bars
  static const ink = Color(0xFF0B0F0D); // text, main action
  static const ink2 = Color(0xFF2C3430); // secondary text
  static const ink3 = Color(0xFF4A524D); // descriptions, labels (7.9:1 on white)
  static const outline = Color(0xFF8E978F); // button outline
  static const outlineVariant = Color(0xFFD5D9D3); // divider
  static const subtle = Color(0xFFF1F2EF);
  static const containerHigh = Color(0xFFE4E7E2);
  static const containerHighest = Color(0xFFDDE1DB);
  static const disabled = Color(0xFFC9CEC8);

  // Light theme – step type (what to scan)
  static const location = Color(0xFF1F4FD1); // location
  static const article = Color(0xFF6B2BD9); // item / tag
  static const package = Color(0xFFA3195B); // parcel (SSCC)

  // Light theme – states
  static const done = Color(0xFF13803B);
  static const doneContainer = Color(0xFFDDF3E3);
  static const onDoneContainer = Color(0xFF0A4A21);
  static const error = Color(0xFFC8102E);
  static const errorContainer = Color(0xFFFCE3E6);
  static const onErrorContainer = Color(0xFF8E0B20);
  static const warn = Color(0xFFB34D00);
  static const warnContainer = Color(0xFFFFE8D1);
  static const onWarnContainer = Color(0xFF5C2800);
  static const quarantine = Color(0xFFFFC400); // + ink stripes

  // Dark theme
  static const darkGround = Color(0xFF0B0F0D);
  static const darkSurface = Color(0xFF182019);
  static const darkSurfaceHigh = Color(0xFF222B25);
  static const darkInk = Color(0xFFF2F5F1);
  static const darkInk2 = Color(0xFFB9C2BB);
  static const darkOutline = Color(0xFF6B746E);
  static const darkOutlineVariant = Color(0xFF2E3832);
  static const darkLocation = Color(0xFF2F62E8);
  static const darkLocationText = Color(0xFF7FA2FF);
  static const darkArticle = Color(0xFF7B3FF0);
  static const darkArticleText = Color(0xFFB69BFF);
  static const darkPackage = Color(0xFFB8226A);
  static const darkPackageText = Color(0xFFFF7DB8);
  static const darkDone = Color(0xFF3DBE6C);
  static const darkDoneBlock = Color(0xFF0F5A2A);
  static const darkDoneContainer = Color(0xFF12301D);
  static const darkOnDoneContainer = Color(0xFFA8F0C2);
  static const darkError = Color(0xFFFF5A6E);
  static const darkErrorBlock = Color(0xFFB3102A);
  static const darkErrorContainer = Color(0xFF3A0A12);
  static const darkOnErrorContainer = Color(0xFFFFB3BD);
  static const darkWarn = Color(0xFFFF9A3D);
  static const darkWarnContainer = Color(0xFF4A2400);
  static const darkOnWarnContainer = Color(0xFFFFD9B3);

  static const scrim = Color(0x9E0B0F0D); // 62 % ink under the bottom sheet
}

// ---------------------------------------------------------------------------
// Sizes and durations
// ---------------------------------------------------------------------------

/// The small screen of a reader (Zebra MC3300x, 320 dp wide): the compact theme and compact layouts.
bool isCompact(BuildContext context) => MediaQuery.sizeOf(context).width < 380;

abstract final class StowSizes {
  static const double touchMin = 56; // minimum for every touch target
  static const double primaryButton = 72; // main action
  static const double answerButton = 88; // Yes / No in a question
  static const double qtyButton = 80; // −/+ next to the quantity
  static const double appBar = 64;
  // Zebra scanner (narrow, short screen): smaller, still comfortable to tap with a glove
  static const double appBarCompact = 48;
  static const double primaryCompact = 52;
  static const double touchCompact = 44;
  static const double qtyButtonCompact = 52;
  static const double progressBar = 4; // loading bar under the header
  static const double stepBar = 8; // step progress bar
  static const double errorFrame = 8; // red screen frame on error

  static const double gapPrimary = 16; // between the main and a side action
  static const double gapSecondary = 12; // between side actions
  static const double screenPadding = 16;

  static const double radiusButton = 12;
  static const double radiusPrimary = 16;
  static const double radiusAnswer = 18;
  static const double radiusCard = 20;
  static const double radiusSheet = 28;

  static const Duration successFlash = Duration(milliseconds: 1500);
  static const Duration errorFrameFlash = Duration(milliseconds: 1500);
  static const Duration stepChange = Duration(milliseconds: 200);
  static const Duration waitShown = Duration(milliseconds: 400); // then the „Waiting for server…“ card
}

/// Step type – sets the color and icon of the „What to scan“ strip.
///
/// Icons (material_symbols_icons): location → Symbols.shelves,
/// article → Symbols.barcode, package → Symbols.package_2,
/// count → Symbols.pin (or „123“).
enum ScanKind { location, article, package, count }

// ---------------------------------------------------------------------------
// StowColors – colors that ColorScheme lacks
// ---------------------------------------------------------------------------

@immutable
class StowColors extends ThemeExtension<StowColors> {
  const StowColors({
    required this.location,
    required this.article,
    required this.package,
    required this.count,
    required this.onScan,
    required this.onCount,
    required this.locationText,
    required this.articleText,
    required this.packageText,
    required this.done,
    required this.doneBlock,
    required this.doneContainer,
    required this.onDoneContainer,
    required this.error,
    required this.errorBlock,
    required this.errorContainer,
    required this.onErrorContainer,
    required this.warn,
    required this.warnContainer,
    required this.onWarnContainer,
    required this.quarantine,
    required this.onQuarantine,
    required this.disabled,
    required this.onDisabled,
  });

  /// Fills of the „What to scan“ strip (text on them is [onScan], for the quantity [onCount]).
  final Color location;
  final Color article;
  final Color package;
  final Color count;
  final Color onScan;
  final Color onCount;

  /// Code color on the card (e.g. the large „A-01-1“) while it is being scanned.
  final Color locationText;
  final Color articleText;
  final Color packageText;

  /// Done: [done] for icons and text on a surface, [doneBlock] as a fill with white
  /// text (success strip, Done screen).
  final Color done;
  final Color doneBlock;
  final Color doneContainer;
  final Color onDoneContainer;

  /// Error: [errorBlock] is a solid red block with white text, and the screen frame.
  final Color error;
  final Color errorBlock;
  final Color errorContainer;
  final Color onErrorContainer;

  /// Warning: orange background [warnContainer] with [warn] borders.
  final Color warn;
  final Color warnContainer;
  final Color onWarnContainer;

  /// Quarantine and damaged goods: yellow-black stripes (QuarantineStripesPainter).
  final Color quarantine;
  final Color onQuarantine;

  /// Disabled main button (grey, never disappears).
  final Color disabled;
  final Color onDisabled;

  Color scanFill(ScanKind kind) => switch (kind) {
        ScanKind.location => location,
        ScanKind.article => article,
        ScanKind.package => package,
        ScanKind.count => count,
      };

  Color onScanFill(ScanKind kind) =>
      kind == ScanKind.count ? onCount : onScan;

  Color scanText(ScanKind kind) => switch (kind) {
        ScanKind.location => locationText,
        ScanKind.article => articleText,
        ScanKind.package => packageText,
        ScanKind.count => count,
      };

  static const light = StowColors(
    location: StowPalette.location,
    article: StowPalette.article,
    package: StowPalette.package,
    count: StowPalette.ink,
    onScan: StowPalette.white,
    onCount: StowPalette.white,
    locationText: StowPalette.location,
    articleText: StowPalette.article,
    packageText: StowPalette.package,
    done: StowPalette.done,
    doneBlock: StowPalette.done,
    doneContainer: StowPalette.doneContainer,
    onDoneContainer: StowPalette.onDoneContainer,
    error: StowPalette.error,
    errorBlock: StowPalette.error,
    errorContainer: StowPalette.errorContainer,
    onErrorContainer: StowPalette.onErrorContainer,
    warn: StowPalette.warn,
    warnContainer: StowPalette.warnContainer,
    onWarnContainer: StowPalette.onWarnContainer,
    quarantine: StowPalette.quarantine,
    onQuarantine: StowPalette.ink,
    disabled: StowPalette.disabled,
    onDisabled: StowPalette.ink3,
  );

  static const dark = StowColors(
    location: StowPalette.darkLocation,
    article: StowPalette.darkArticle,
    package: StowPalette.darkPackage,
    count: StowPalette.darkInk,
    onScan: StowPalette.white,
    onCount: StowPalette.ink,
    locationText: StowPalette.darkLocationText,
    articleText: StowPalette.darkArticleText,
    packageText: StowPalette.darkPackageText,
    done: StowPalette.darkDone,
    doneBlock: StowPalette.darkDoneBlock,
    doneContainer: StowPalette.darkDoneContainer,
    onDoneContainer: StowPalette.darkOnDoneContainer,
    error: StowPalette.darkError,
    errorBlock: StowPalette.darkErrorBlock,
    errorContainer: StowPalette.darkErrorContainer,
    onErrorContainer: StowPalette.darkOnErrorContainer,
    warn: StowPalette.darkWarn,
    warnContainer: StowPalette.darkWarnContainer,
    onWarnContainer: StowPalette.darkOnWarnContainer,
    quarantine: StowPalette.quarantine,
    onQuarantine: StowPalette.ink,
    disabled: StowPalette.darkOutlineVariant,
    onDisabled: StowPalette.outline,
  );

  @override
  StowColors copyWith({
    Color? location,
    Color? article,
    Color? package,
    Color? count,
    Color? onScan,
    Color? onCount,
    Color? locationText,
    Color? articleText,
    Color? packageText,
    Color? done,
    Color? doneBlock,
    Color? doneContainer,
    Color? onDoneContainer,
    Color? error,
    Color? errorBlock,
    Color? errorContainer,
    Color? onErrorContainer,
    Color? warn,
    Color? warnContainer,
    Color? onWarnContainer,
    Color? quarantine,
    Color? onQuarantine,
    Color? disabled,
    Color? onDisabled,
  }) {
    return StowColors(
      location: location ?? this.location,
      article: article ?? this.article,
      package: package ?? this.package,
      count: count ?? this.count,
      onScan: onScan ?? this.onScan,
      onCount: onCount ?? this.onCount,
      locationText: locationText ?? this.locationText,
      articleText: articleText ?? this.articleText,
      packageText: packageText ?? this.packageText,
      done: done ?? this.done,
      doneBlock: doneBlock ?? this.doneBlock,
      doneContainer: doneContainer ?? this.doneContainer,
      onDoneContainer: onDoneContainer ?? this.onDoneContainer,
      error: error ?? this.error,
      errorBlock: errorBlock ?? this.errorBlock,
      errorContainer: errorContainer ?? this.errorContainer,
      onErrorContainer: onErrorContainer ?? this.onErrorContainer,
      warn: warn ?? this.warn,
      warnContainer: warnContainer ?? this.warnContainer,
      onWarnContainer: onWarnContainer ?? this.onWarnContainer,
      quarantine: quarantine ?? this.quarantine,
      onQuarantine: onQuarantine ?? this.onQuarantine,
      disabled: disabled ?? this.disabled,
      onDisabled: onDisabled ?? this.onDisabled,
    );
  }

  @override
  StowColors lerp(ThemeExtension<StowColors>? other, double t) {
    if (other is! StowColors) return this;
    Color l(Color a, Color b) => Color.lerp(a, b, t)!;
    return StowColors(
      location: l(location, other.location),
      article: l(article, other.article),
      package: l(package, other.package),
      count: l(count, other.count),
      onScan: l(onScan, other.onScan),
      onCount: l(onCount, other.onCount),
      locationText: l(locationText, other.locationText),
      articleText: l(articleText, other.articleText),
      packageText: l(packageText, other.packageText),
      done: l(done, other.done),
      doneBlock: l(doneBlock, other.doneBlock),
      doneContainer: l(doneContainer, other.doneContainer),
      onDoneContainer: l(onDoneContainer, other.onDoneContainer),
      error: l(error, other.error),
      errorBlock: l(errorBlock, other.errorBlock),
      errorContainer: l(errorContainer, other.errorContainer),
      onErrorContainer: l(onErrorContainer, other.onErrorContainer),
      warn: l(warn, other.warn),
      warnContainer: l(warnContainer, other.warnContainer),
      onWarnContainer: l(onWarnContainer, other.onWarnContainer),
      quarantine: l(quarantine, other.quarantine),
      onQuarantine: l(onQuarantine, other.onQuarantine),
      disabled: l(disabled, other.disabled),
      onDisabled: l(onDisabled, other.onDisabled),
    );
  }
}

// ---------------------------------------------------------------------------
// StowText – large type that TextTheme lacks
// ---------------------------------------------------------------------------

const String kStowMono = 'RobotoMono';
// the Android font, named everywhere: the tests of the reader layout then measure with the same font
const String kStowSans = 'Roboto';
const List<String> _monoFallback = ['monospace'];
const List<FontFeature> _tabular = [FontFeature.tabularFigures()];

@immutable
class StowText extends ThemeExtension<StowText> {
  const StowText({
    required this.locationHero,
    required this.countHero,
    required this.countUnit,
    required this.scanLabel,
    required this.scanTarget,
    required this.scanTitle,
    required this.code,
    required this.label,
    required this.headline,
  });

  /// Location on the task card: „A-01-1“, Mono 76/700. Use 52 on a Zebra.
  final TextStyle locationHero;

  /// Quantity: „4“, Roboto 68/900, tabular figures. 52 on a Zebra.
  final TextStyle countHero;

  /// Unit after the quantity: „pcs“, 26/700.
  final TextStyle countUnit;

  /// „SCAN LOCATION“ in the strip, 15/800, letter-spaced.
  final TextStyle scanLabel;

  /// Scan target in the strip: „A-01-1“, Mono 36/700.
  final TextStyle scanTarget;

  /// Scan target as a word: „Parcel label“, 28/900.
  final TextStyle scanTitle;

  /// Code in a line and in text: „ZS-K6“, Mono 22/700.
  final TextStyle code;

  /// Label above a value: „LOCATION“, „QUANTITY“, 13/700, uppercase.
  final TextStyle label;

  /// Error / question title: „Different item“, 30/900.
  final TextStyle headline;

  factory StowText.forColors({required Color ink, required Color muted}) {
    return StowText(
      locationHero: TextStyle(
        fontFamily: kStowMono,
        fontFamilyFallback: _monoFallback,
        fontSize: 76,
        height: 1,
        fontWeight: FontWeight.w700,
        letterSpacing: -1.5,
        color: ink,
      ),
      countHero: TextStyle(
        fontFamily: kStowSans,
        fontSize: 68,
        height: 0.95,
        fontWeight: FontWeight.w900,
        fontFeatures: _tabular,
        color: ink,
      ),
      countUnit: TextStyle(
        fontFamily: kStowSans,
        fontSize: 26,
        fontWeight: FontWeight.w700,
        color: ink,
      ),
      scanLabel: const TextStyle(
        fontFamily: kStowSans,
        fontSize: 15,
        fontWeight: FontWeight.w800,
        letterSpacing: 1.5,
      ),
      scanTarget: const TextStyle(
        fontFamily: kStowMono,
        fontFamilyFallback: _monoFallback,
        fontSize: 36,
        height: 1.1,
        fontWeight: FontWeight.w700,
      ),
      scanTitle: const TextStyle(
        fontFamily: kStowSans,
        fontSize: 28,
        height: 1.1,
        fontWeight: FontWeight.w900,
      ),
      code: TextStyle(
        fontFamily: kStowMono,
        fontFamilyFallback: _monoFallback,
        fontSize: 22,
        fontWeight: FontWeight.w700,
        color: ink,
      ),
      label: TextStyle(
        fontFamily: kStowSans,
        fontSize: 13,
        fontWeight: FontWeight.w700,
        letterSpacing: 1.0,
        color: muted,
      ),
      headline: const TextStyle(
        fontFamily: kStowSans,
        fontSize: 30,
        height: 1.1,
        fontWeight: FontWeight.w900,
      ),
    );
  }

  /// Smaller version for the Zebra scanner (~360 dp wide).
  StowText compact() => copyWith(
        locationHero: locationHero.copyWith(fontSize: 40),
        countHero: countHero.copyWith(fontSize: 40),
        countUnit: countUnit.copyWith(fontSize: 20),
        scanLabel: scanLabel.copyWith(fontSize: 13),
        scanTarget: scanTarget.copyWith(fontSize: 24),
        scanTitle: scanTitle.copyWith(fontSize: 19),
        code: code.copyWith(fontSize: 18),
        headline: headline.copyWith(fontSize: 24),
      );

  @override
  StowText copyWith({
    TextStyle? locationHero,
    TextStyle? countHero,
    TextStyle? countUnit,
    TextStyle? scanLabel,
    TextStyle? scanTarget,
    TextStyle? scanTitle,
    TextStyle? code,
    TextStyle? label,
    TextStyle? headline,
  }) {
    return StowText(
      locationHero: locationHero ?? this.locationHero,
      countHero: countHero ?? this.countHero,
      countUnit: countUnit ?? this.countUnit,
      scanLabel: scanLabel ?? this.scanLabel,
      scanTarget: scanTarget ?? this.scanTarget,
      scanTitle: scanTitle ?? this.scanTitle,
      code: code ?? this.code,
      label: label ?? this.label,
      headline: headline ?? this.headline,
    );
  }

  @override
  StowText lerp(ThemeExtension<StowText>? other, double t) {
    if (other is! StowText) return this;
    TextStyle l(TextStyle a, TextStyle b) => TextStyle.lerp(a, b, t)!;
    return StowText(
      locationHero: l(locationHero, other.locationHero),
      countHero: l(countHero, other.countHero),
      countUnit: l(countUnit, other.countUnit),
      scanLabel: l(scanLabel, other.scanLabel),
      scanTarget: l(scanTarget, other.scanTarget),
      scanTitle: l(scanTitle, other.scanTitle),
      code: l(code, other.code),
      label: l(label, other.label),
      headline: l(headline, other.headline),
    );
  }
}

// ---------------------------------------------------------------------------
// Theme
// ---------------------------------------------------------------------------

abstract final class StowTheme {
  static ThemeData light() => _build(_lightScheme, StowColors.light);
  static ThemeData dark() => _build(_darkScheme, StowColors.dark);

  /// Theme for the Zebra scanner (MC3300x: 320 × 533 dp): same colors, smaller large type, a lower header
  /// and buttons, so that the task card also fits on the screen.
  static ThemeData compact(ThemeData base) {
    final text = base.extension<StowText>()!;
    final primary = base.filledButtonTheme.style!;
    final secondary = base.outlinedButtonTheme.style!;
    final icon = base.iconButtonTheme.style!;
    return base.copyWith(
      materialTapTargetSize: MaterialTapTargetSize.shrinkWrap,
      appBarTheme: base.appBarTheme.copyWith(
        toolbarHeight: StowSizes.appBarCompact,
        titleTextStyle: base.appBarTheme.titleTextStyle!.copyWith(fontSize: 19),
      ),
      filledButtonTheme: FilledButtonThemeData(
        style: primary.copyWith(
          minimumSize: const WidgetStatePropertyAll(Size.fromHeight(StowSizes.primaryCompact)),
          textStyle: const WidgetStatePropertyAll(
              TextStyle(fontFamily: kStowSans, fontSize: 19, fontWeight: FontWeight.w800, letterSpacing: 0.6)),
          iconSize: const WidgetStatePropertyAll(26),
          padding: const WidgetStatePropertyAll(EdgeInsets.symmetric(horizontal: 12)),
        ),
      ),
      outlinedButtonTheme: OutlinedButtonThemeData(
        style: secondary.copyWith(
          minimumSize: const WidgetStatePropertyAll(Size(StowSizes.touchCompact, StowSizes.touchCompact)),
          padding: const WidgetStatePropertyAll(EdgeInsets.symmetric(horizontal: 8)),
          textStyle: const WidgetStatePropertyAll(TextStyle(fontFamily: kStowSans, fontSize: 15, fontWeight: FontWeight.w600)),
          iconSize: const WidgetStatePropertyAll(20),
        ),
      ),
      iconButtonTheme: IconButtonThemeData(
        style: icon.copyWith(
          minimumSize: const WidgetStatePropertyAll(Size(StowSizes.touchCompact, StowSizes.touchCompact)),
          iconSize: const WidgetStatePropertyAll(24),
        ),
      ),
      extensions: <ThemeExtension<dynamic>>[
        base.extension<StowColors>()!,
        text.compact(),
      ],
    );
  }

  static const ColorScheme _lightScheme = ColorScheme(
    brightness: Brightness.light,
    primary: StowPalette.ink,
    onPrimary: StowPalette.white,
    primaryContainer: StowPalette.containerHighest,
    onPrimaryContainer: StowPalette.ink,
    secondary: StowPalette.location,
    onSecondary: StowPalette.white,
    tertiary: StowPalette.article,
    onTertiary: StowPalette.white,
    error: StowPalette.error,
    onError: StowPalette.white,
    errorContainer: StowPalette.errorContainer,
    onErrorContainer: StowPalette.onErrorContainer,
    surface: StowPalette.ground,
    onSurface: StowPalette.ink,
    onSurfaceVariant: StowPalette.ink3,
    surfaceContainerLowest: StowPalette.white,
    surfaceContainerLow: StowPalette.white,
    surfaceContainer: StowPalette.subtle,
    surfaceContainerHigh: StowPalette.containerHigh,
    surfaceContainerHighest: StowPalette.containerHighest,
    outline: StowPalette.outline,
    outlineVariant: StowPalette.outlineVariant,
    inverseSurface: StowPalette.ink,
    onInverseSurface: StowPalette.darkInk,
    inversePrimary: StowPalette.darkInk,
    shadow: Color(0xFF000000),
    scrim: StowPalette.scrim,
    surfaceTint: Color(0x00000000),
  );

  static const ColorScheme _darkScheme = ColorScheme(
    brightness: Brightness.dark,
    primary: StowPalette.darkInk,
    onPrimary: StowPalette.ink,
    primaryContainer: StowPalette.darkSurfaceHigh,
    onPrimaryContainer: StowPalette.darkInk,
    secondary: StowPalette.darkLocationText,
    onSecondary: StowPalette.ink,
    tertiary: StowPalette.darkArticleText,
    onTertiary: StowPalette.ink,
    error: StowPalette.darkError,
    onError: StowPalette.ink,
    errorContainer: StowPalette.darkErrorContainer,
    onErrorContainer: StowPalette.darkOnErrorContainer,
    surface: StowPalette.darkGround,
    onSurface: StowPalette.darkInk,
    onSurfaceVariant: StowPalette.darkInk2,
    surfaceContainerLowest: StowPalette.darkSurface,
    surfaceContainerLow: StowPalette.darkSurface,
    surfaceContainer: StowPalette.darkSurface,
    surfaceContainerHigh: StowPalette.darkSurfaceHigh,
    surfaceContainerHighest: StowPalette.darkSurfaceHigh,
    outline: StowPalette.darkOutline,
    outlineVariant: StowPalette.darkOutlineVariant,
    inverseSurface: StowPalette.darkInk,
    onInverseSurface: StowPalette.ink,
    inversePrimary: StowPalette.ink,
    shadow: Color(0xFF000000),
    scrim: StowPalette.scrim,
    surfaceTint: Color(0x00000000),
  );

  static ThemeData _build(ColorScheme cs, StowColors sc) {
    final isDark = cs.brightness == Brightness.dark;
    final card = cs.surfaceContainerLowest;

    final textTheme = TextTheme(
      headlineMedium: const TextStyle(fontFamily: kStowSans, fontSize: 30, height: 1.1, fontWeight: FontWeight.w900),
      headlineSmall: const TextStyle(fontFamily: kStowSans, fontSize: 26, height: 1.2, fontWeight: FontWeight.w800),
      titleLarge: const TextStyle(fontFamily: kStowSans, fontSize: 22, fontWeight: FontWeight.w700),
      titleMedium: const TextStyle(fontFamily: kStowSans, fontSize: 18, fontWeight: FontWeight.w700),
      bodyLarge: const TextStyle(fontFamily: kStowSans, fontSize: 18, height: 1.3),
      bodyMedium: const TextStyle(fontFamily: kStowSans, fontSize: 16, height: 1.4),
      bodySmall: TextStyle(fontFamily: kStowSans, fontSize: 14, height: 1.4, color: cs.onSurfaceVariant),
      labelLarge: const TextStyle(fontFamily: kStowSans, fontSize: 17, fontWeight: FontWeight.w600),
      labelMedium: TextStyle(
        fontFamily: kStowSans,
        fontSize: 13,
        fontWeight: FontWeight.w700,
        letterSpacing: 1.0,
        color: cs.onSurfaceVariant,
      ),
    ).apply(bodyColor: cs.onSurface, displayColor: cs.onSurface);

    return ThemeData(
      useMaterial3: true,
      fontFamily: kStowSans,
      colorScheme: cs,
      scaffoldBackgroundColor: cs.surface,
      textTheme: textTheme,
      materialTapTargetSize: MaterialTapTargetSize.padded,
      visualDensity: VisualDensity.standard,
      extensions: <ThemeExtension<dynamic>>[
        sc,
        StowText.forColors(ink: cs.onSurface, muted: cs.onSurfaceVariant),
      ],

      // Header 64 dp: back, small process name, document number.
      appBarTheme: AppBarTheme(
        toolbarHeight: StowSizes.appBar,
        backgroundColor: card,
        foregroundColor: cs.onSurface,
        surfaceTintColor: Colors.transparent,
        elevation: 0,
        scrolledUnderElevation: 0,
        centerTitle: false,
        titleSpacing: 0,
        iconTheme: IconThemeData(color: cs.onSurface, size: 28),
        actionsIconTheme: IconThemeData(color: cs.onSurface, size: 28),
        titleTextStyle: TextStyle(
          fontFamily: kStowSans,
          fontSize: 22,
          fontWeight: FontWeight.w700,
          color: cs.onSurface,
        ),
      ),

      // Main action: 72 dp, ink, full width, UPPERCASE text.
      filledButtonTheme: FilledButtonThemeData(style: _primaryStyle(cs, sc)),

      // Side action: 56 dp, 2 dp outline.
      outlinedButtonTheme: OutlinedButtonThemeData(
        style: _secondaryStyle(cs, isDark),
      ),

      textButtonTheme: TextButtonThemeData(
        style: ButtonStyle(
          minimumSize: const WidgetStatePropertyAll(
            Size(StowSizes.touchMin, StowSizes.touchMin),
          ),
          foregroundColor: WidgetStatePropertyAll(cs.onSurface),
          textStyle: const WidgetStatePropertyAll(
            TextStyle(fontFamily: kStowSans, fontSize: 17, fontWeight: FontWeight.w700),
          ),
          shape: const WidgetStatePropertyAll(
            RoundedRectangleBorder(
              borderRadius: BorderRadius.all(
                Radius.circular(StowSizes.radiusButton),
              ),
            ),
          ),
        ),
      ),

      iconButtonTheme: IconButtonThemeData(
        style: ButtonStyle(
          minimumSize: const WidgetStatePropertyAll(
            Size(StowSizes.touchMin, StowSizes.touchMin),
          ),
          iconSize: const WidgetStatePropertyAll(28),
          foregroundColor: WidgetStatePropertyAll(cs.onSurface),
          shape: const WidgetStatePropertyAll(
            RoundedRectangleBorder(
              borderRadius: BorderRadius.all(
                Radius.circular(StowSizes.radiusButton),
              ),
            ),
          ),
        ),
      ),

      iconTheme: IconThemeData(color: cs.onSurface, size: 28),

      cardTheme: CardThemeData(
        color: card,
        surfaceTintColor: Colors.transparent,
        elevation: isDark ? 0 : 1,
        shadowColor: const Color(0x33000000),
        margin: EdgeInsets.zero,
        clipBehavior: Clip.antiAlias,
        shape: RoundedRectangleBorder(
          borderRadius: const BorderRadius.all(
            Radius.circular(StowSizes.radiusCard),
          ),
          side: isDark
              ? BorderSide(color: cs.outlineVariant)
              : BorderSide.none,
        ),
      ),

      // Yes/no questions and dialogs go into the bottom sheet (under the thumb).
      bottomSheetTheme: BottomSheetThemeData(
        backgroundColor: card,
        modalBackgroundColor: card,
        surfaceTintColor: Colors.transparent,
        modalBarrierColor: StowPalette.scrim,
        showDragHandle: true,
        dragHandleColor: cs.outlineVariant,
        dragHandleSize: const Size(48, 5),
        elevation: 0,
        modalElevation: 0,
        shape: const RoundedRectangleBorder(
          borderRadius: BorderRadius.vertical(
            top: Radius.circular(StowSizes.radiusSheet),
          ),
        ),
      ),

      // Loading: a thin bar under the header, never blocks scanning.
      progressIndicatorTheme: ProgressIndicatorThemeData(
        color: cs.onSurface,
        linearTrackColor: cs.outlineVariant,
        linearMinHeight: StowSizes.progressBar,
        circularTrackColor: cs.outlineVariant,
      ),

      dividerTheme: DividerThemeData(
        color: cs.outlineVariant,
        thickness: 1,
        space: 1,
      ),

      // Fields (connection, sign-in, manual code entry).
      inputDecorationTheme: InputDecorationTheme(
        filled: true,
        fillColor: card,
        contentPadding: const EdgeInsets.symmetric(horizontal: 16, vertical: 18),
        labelStyle: TextStyle(
          fontFamily: kStowSans,
          fontSize: 17,
          fontWeight: FontWeight.w600,
          color: cs.onSurfaceVariant,
        ),
        floatingLabelStyle: TextStyle(
          fontFamily: kStowSans,
          fontSize: 17,
          fontWeight: FontWeight.w700,
          color: cs.onSurface,
        ),
        hintStyle: TextStyle(fontFamily: kStowSans, fontSize: 19, color: cs.onSurfaceVariant),
        errorStyle: TextStyle(
          fontFamily: kStowSans,
          fontSize: 15,
          fontWeight: FontWeight.w700,
          color: cs.error,
        ),
        border: _inputBorder(cs.outline, 2),
        enabledBorder: _inputBorder(cs.outline, 2),
        focusedBorder: _inputBorder(cs.onSurface, 3),
        errorBorder: _inputBorder(cs.error, 3),
        focusedErrorBorder: _inputBorder(cs.error, 3),
        disabledBorder: _inputBorder(cs.outlineVariant, 2),
      ),

      // Badge with the amount of work on a Home tile.
      badgeTheme: BadgeThemeData(
        backgroundColor: cs.primary,
        textColor: cs.onPrimary,
        largeSize: 40,
        smallSize: 10,
        padding: const EdgeInsets.symmetric(horizontal: 10),
        textStyle: const TextStyle(
          fontFamily: kStowSans,
          fontSize: 22,
          fontWeight: FontWeight.w900,
          fontFeatures: _tabular,
        ),
      ),
    );
  }

  static OutlineInputBorder _inputBorder(Color color, double width) {
    return OutlineInputBorder(
      borderRadius: const BorderRadius.all(
        Radius.circular(StowSizes.radiusButton),
      ),
      borderSide: BorderSide(color: color, width: width),
    );
  }

  static ButtonStyle _primaryStyle(ColorScheme cs, StowColors sc) {
    Color fg(Set<WidgetState> s) =>
        s.contains(WidgetState.disabled) ? sc.onDisabled : cs.onPrimary;
    return ButtonStyle(
      minimumSize: const WidgetStatePropertyAll(
        Size.fromHeight(StowSizes.primaryButton),
      ),
      padding: const WidgetStatePropertyAll(
        EdgeInsets.symmetric(horizontal: 20),
      ),
      shape: const WidgetStatePropertyAll(
        RoundedRectangleBorder(
          borderRadius: BorderRadius.all(
            Radius.circular(StowSizes.radiusPrimary),
          ),
        ),
      ),
      elevation: const WidgetStatePropertyAll(0),
      textStyle: const WidgetStatePropertyAll(
        TextStyle(fontFamily: kStowSans, fontSize: 22, fontWeight: FontWeight.w800, letterSpacing: 0.9),
      ),
      iconSize: const WidgetStatePropertyAll(32),
      backgroundColor: WidgetStateProperty.resolveWith(
        (s) => s.contains(WidgetState.disabled) ? sc.disabled : cs.primary,
      ),
      foregroundColor: WidgetStateProperty.resolveWith(fg),
      iconColor: WidgetStateProperty.resolveWith(fg),
      overlayColor: WidgetStateProperty.resolveWith(
        (s) => s.contains(WidgetState.pressed)
            ? cs.onPrimary.withValues(alpha: 0.16)
            : null,
      ),
    );
  }

  static ButtonStyle _secondaryStyle(ColorScheme cs, bool isDark) {
    Color fg(Set<WidgetState> s) =>
        s.contains(WidgetState.disabled) ? cs.onSurfaceVariant : cs.onSurface;
    return ButtonStyle(
      minimumSize: const WidgetStatePropertyAll(
        Size(StowSizes.touchMin, StowSizes.touchMin),
      ),
      padding: const WidgetStatePropertyAll(
        EdgeInsets.symmetric(horizontal: 14),
      ),
      shape: const WidgetStatePropertyAll(
        RoundedRectangleBorder(
          borderRadius: BorderRadius.all(
            Radius.circular(StowSizes.radiusButton),
          ),
        ),
      ),
      side: WidgetStateProperty.resolveWith(
        (s) => BorderSide(
          width: 2,
          color: s.contains(WidgetState.disabled) ? cs.outlineVariant : cs.outline,
        ),
      ),
      backgroundColor: WidgetStatePropertyAll(
        isDark ? Colors.transparent : cs.surfaceContainerLowest,
      ),
      textStyle: const WidgetStatePropertyAll(
        TextStyle(fontFamily: kStowSans, fontSize: 17, fontWeight: FontWeight.w600),
      ),
      iconSize: const WidgetStatePropertyAll(22),
      foregroundColor: WidgetStateProperty.resolveWith(fg),
      iconColor: WidgetStateProperty.resolveWith(fg),
    );
  }

  // -------------------------------------------------------------------------
  // Styles for specific places. Pass them to a button's `style:` – they are merged
  // with the theme (set values take precedence).
  // -------------------------------------------------------------------------

  /// YES in the question bottom sheet: FilledButton.icon(style: answerYes(...)).
  static ButtonStyle answerYes() => const ButtonStyle(
        minimumSize: WidgetStatePropertyAll(
          Size.fromHeight(StowSizes.answerButton),
        ),
        shape: WidgetStatePropertyAll(
          RoundedRectangleBorder(
            borderRadius: BorderRadius.all(
              Radius.circular(StowSizes.radiusAnswer),
            ),
          ),
        ),
        textStyle: WidgetStatePropertyAll(
          TextStyle(fontFamily: kStowSans, fontSize: 24, fontWeight: FontWeight.w900, letterSpacing: 0.7),
        ),
        iconSize: WidgetStatePropertyAll(32),
      );

  /// NO in the question bottom sheet: OutlinedButton.icon(style: answerNo(cs)).
  static ButtonStyle answerNo(ColorScheme cs) => answerYes().copyWith(
        side: WidgetStatePropertyAll(BorderSide(color: cs.onSurface, width: 3)),
      );

  /// Irreversible action (Undo last scan, Cancel return): red outline.
  /// Always with a confirmation.
  static ButtonStyle destructive(StowColors sc) => ButtonStyle(
        side: WidgetStatePropertyAll(BorderSide(color: sc.error, width: 2)),
        foregroundColor: WidgetStatePropertyAll(sc.error),
        iconColor: WidgetStatePropertyAll(sc.error),
      );

  /// −/+ next to the quantity: IconButton.outlined(style: qtyButton(cs)).
  static ButtonStyle qtyButton(ColorScheme cs) => ButtonStyle(
        minimumSize: const WidgetStatePropertyAll(
          Size.square(StowSizes.qtyButton),
        ),
        iconSize: const WidgetStatePropertyAll(44),
        shape: const WidgetStatePropertyAll(CircleBorder()),
        side: WidgetStatePropertyAll(BorderSide(color: cs.onSurface, width: 3)),
        foregroundColor: WidgetStatePropertyAll(cs.onSurface),
      );

  /// Icon buttons on the colored „What to scan“ strip (keyboard, camera).
  static ButtonStyle onScanBar(Color onFill) => ButtonStyle(
        minimumSize: const WidgetStatePropertyAll(
          Size.square(StowSizes.touchMin),
        ),
        iconSize: const WidgetStatePropertyAll(28),
        foregroundColor: WidgetStatePropertyAll(onFill),
        backgroundColor: WidgetStatePropertyAll(onFill.withValues(alpha: 0.12)),
        side: WidgetStatePropertyAll(
          BorderSide(color: onFill.withValues(alpha: 0.55), width: 2),
        ),
        shape: const WidgetStatePropertyAll(
          RoundedRectangleBorder(
            borderRadius: BorderRadius.all(
              Radius.circular(StowSizes.radiusButton),
            ),
          ),
        ),
      );
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

extension StowThemeContext on BuildContext {
  StowColors get stowColors => Theme.of(this).extension<StowColors>()!;
  StowText get stowText => Theme.of(this).extension<StowText>()!;
}

/// Yellow-black stripes for quarantine and damaged goods (45°, 12 dp).
///
///   CustomPaint(
///     painter: const QuarantineStripesPainter(),
///     child: Padding(padding: const EdgeInsets.all(4), child: ...),
///   )
class QuarantineStripesPainter extends CustomPainter {
  const QuarantineStripesPainter({
    this.stripe = 12,
    this.background = StowPalette.quarantine,
    this.foreground = StowPalette.ink,
  });

  final double stripe;
  final Color background;
  final Color foreground;

  @override
  void paint(Canvas canvas, Size size) {
    final rect = Offset.zero & size;
    canvas.save();
    canvas.clipRect(rect);
    canvas.drawRect(rect, Paint()..color = background);
    final paint = Paint()..color = foreground;
    final h = size.height;
    for (double x = -h; x < size.width + h; x += stripe * 2) {
      final path = Path()
        ..moveTo(x, h)
        ..lineTo(x + stripe, h)
        ..lineTo(x + stripe + h, 0)
        ..lineTo(x + h, 0)
        ..close();
      canvas.drawPath(path, paint);
    }
    canvas.restore();
  }

  @override
  bool shouldRepaint(QuarantineStripesPainter oldDelegate) =>
      oldDelegate.stripe != stripe ||
      oldDelegate.background != background ||
      oldDelegate.foreground != foreground;
}
