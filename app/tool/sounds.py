"""Builds app/assets/sounds/*.ogg from the ElevenLabs downloads (design/17, appendix A).

Each sound: silence trimmed at both ends, cut to the longest length of its kind (with a fade-out), loudness made
even (RMS target of the kind, peak at most -1 dBFS), mono 44.1 kHz Ogg Vorbis. Run again after new downloads:
    py app/tool/sounds.py C:/Users/peter/Downloads
Needs numpy and ffmpeg on PATH.
"""
import glob
import pathlib
import subprocess
import sys

import numpy as np

SR = 44100
# kind: (longest seconds, RMS target)
KINDS = {"chyba": (2.0, 0.25), "ok": (0.4, 0.20), "hotovo": (3.0, 0.18), "pozor": (1.5, 0.22)}
# id: start of the downloaded file name (unique)
SOUNDS = {
    "chyba_1": "Two_short,_low-pitch_#2",
    "chyba_2": "Short_harsh_electron_#2",
    "chyba_3": "Two_quick_soft_but_c_#1",
    "chyba_4": "ANMLFarm-cow_moo",
    "chyba_5": "TOONVox-A_cute,_funny_cartoo",
    "ok_1": "supermarket_barcode__#2",
    "ok_2": "supermarket_barcode__#3",
    "ok_3": "Single_short_high-pi_#4",
    "ok_4": "Very_short_crisp_dig_#4",
    "ok_5": "Very_short_bright_bu_#2-1797530010017",
    "ok_6": "Very_short_bright_bu_#2-1797530038251",
    "ok_7": "Very_short_bright_bu_#3",
    "hotovo_1": "Two_quick_rising_bri_#2",
    "hotovo_2": "Two_quick_rising_bri_#3",
    "hotovo_3": "Two_quick_rising_bri_#4",
    "hotovo_4": "MAGMisc-Sparkling_chimes",
    "hotovo_5": "MAGShim-Soft_magical_portal",
    "hotovo_6": "UIMvmt-Clean_digital_swoosh",
    "hotovo_7": "SPRTMisc-Sound_of_a_cheering",
    "pozor_1": "Three_short_rapid_mi_#2",
    "pozor_2": "Three_short_rapid_mi_#4",
    "pozor_3": "UIAlert-Clean,_high-quality_",
}


def decode(path):
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"],
                       capture_output=True, check=True)
    return np.frombuffer(r.stdout, np.float32).astype(np.float64)


def shape(x, longest, rms_target):
    loud = np.where(np.abs(x) > np.abs(x).max() * 0.02)[0]
    x = x[max(loud[0] - int(0.003 * SR), 0):loud[-1] + int(0.02 * SR)]
    fade = int(0.012 * SR)
    if len(x) > longest * SR:
        x, fade = x[:int(longest * SR)], int(0.15 * SR)
    x = x - x.mean()
    x[-fade:] *= np.linspace(1, 0, fade)
    x[:32] *= np.linspace(0, 1, 32)
    gain = min(0.89 / np.abs(x).max(), rms_target / np.sqrt((x ** 2).mean()))
    return x * gain


def main(src, out):
    out.mkdir(parents=True, exist_ok=True)
    for sid, prefix in SOUNDS.items():
        found = [f for f in glob.glob(str(pathlib.Path(src) / "*.mp3")) if pathlib.Path(f).name.startswith(prefix)]
        assert len(found) == 1, (sid, found)
        x = shape(decode(found[0]), *KINDS[sid.split("_")[0]])
        target = out / f"{sid}.ogg"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", "-",
                        "-c:a", "libvorbis", "-q:a", "5", "-map_metadata", "-1", str(target)],
                       input=x.astype(np.float32).tobytes(), check=True)
        print(f"{sid:9} {len(x) / SR:4.2f} s  peak {np.abs(x).max():.2f}  {target.stat().st_size:6} B  <- {prefix}")


if __name__ == "__main__":
    main(sys.argv[1], pathlib.Path(__file__).resolve().parent.parent / "assets" / "sounds")
