"""
Collect AoT3 music (BGM) from an already extracted folder (made by rdb_extract.extract_files).
Nothing is read from the game archives again.

Found with inspect/inspect_archives.py (root_types.csv + toc/root_toc.csv):
    music lives in root.rdb, type Sound2, every name has "bgm" in it
        SE1_Common_bgm*            -> in game music
        SE1_Common_Cutscene_BGM*   -> cutscene music

    every music bank is a pair, both are needed to play it:
        .srsa (Sound2::AssetData)       -> extracted to <output>/AssetData, small, track list / headers
        .srst (Sound2::StreamAssetData) -> extracted to <output>/StreamAssetData, big, the audio (KA1A codec, one KA1A block per track)

    demo has: bgm_0 (16 tracks), bgm_1 (9), Cutscene_BGM_0 (10), Cutscene_BGM_1 (1, "dummy"), ~291 MB
    SE1_Common_bgm.srst and SE1_Common_Cutscene_BGM.srst are not shipped in the demo (only their .srsa)

Decode: vgmstream-cli (tools/vgmstream, release r2168, win64) opens the .srsa and reads the .srst
with the same name from the same folder, so both get copied into one folder first.
Every track becomes <OUTPUT_FOLDER>/wav/<bank>/<track index>_<track name>.wav
(48 kHz, original channel count, played once without loop / fade).
"""

import os
import shutil
import subprocess

MUSIC_NAME_CONTAINS = "bgm"  # not case sensitive, matches "bgm" and "BGM"
MUSIC_EXTENSIONS = (".srsa", ".srst")
VGMSTREAM_CLI = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools", "vgmstream", "vgmstream-cli.exe")


def is_music_file(name):
    return name.lower().endswith(MUSIC_EXTENSIONS) and MUSIC_NAME_CONTAINS in name.lower()


def wav_convert(MUSIC_FOLDER, WAV_FOLDER):
    """every .srsa in MUSIC_FOLDER that has its .srst next to it gets decoded, all tracks, into WAV_FOLDER/<bank>/"""
    for name in sorted(os.listdir(MUSIC_FOLDER)):
        bank, extension = os.path.splitext(name)
        if extension != ".srsa" or not os.path.exists(os.path.join(MUSIC_FOLDER, bank + ".srst")):
            continue  # no audio shipped for this bank

        BANK_FOLDER = os.path.join(WAV_FOLDER, bank)
        if os.path.isdir(BANK_FOLDER) and os.listdir(BANK_FOLDER):
            continue  # already converted on a previous run

        os.makedirs(BANK_FOLDER, exist_ok=True)
        # -S 0: all subsongs, -i: play once (no loop / fade), ?s = track index, ?n = track name
        subprocess.run([VGMSTREAM_CLI, "-S", "0", "-i", "-o", os.path.join(BANK_FOLDER, "?s_?n.wav"),
                        os.path.join(MUSIC_FOLDER, name)], check=True, stdout=subprocess.DEVNULL)
        print(f"{bank}: {len(os.listdir(BANK_FOLDER))} wav")


def folder_extract(INPUT_FOLDER_PATH, OUTPUT_FOLDER):
    """give the extracted folder, every music .srsa / .srst inside gets copied into OUTPUT_FOLDER (no type folders),
    then every track is decoded to OUTPUT_FOLDER/wav"""
    os.makedirs(OUTPUT_FOLDER, exist_ok=True)

    for root, dirs, files in os.walk(INPUT_FOLDER_PATH):
        if os.path.abspath(root).startswith(os.path.abspath(OUTPUT_FOLDER)):
            continue  # do not walk into our own output

        for name in files:
            if not is_music_file(name):
                continue

            INPUT_PATH = os.path.join(root, name)
            OUTPUT_PATH = os.path.join(OUTPUT_FOLDER, name)

            # skip files already copied on a previous run
            if os.path.exists(OUTPUT_PATH) and os.path.getsize(OUTPUT_PATH) == os.path.getsize(INPUT_PATH):
                continue

            shutil.copyfile(INPUT_PATH, OUTPUT_PATH)
            print(f"{name}: {os.path.getsize(INPUT_PATH) / 1024 ** 2:.1f} MB")

    wav_convert(OUTPUT_FOLDER, os.path.join(OUTPUT_FOLDER, "wav"))
