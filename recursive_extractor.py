import os
import sys
from custom_libraries import rdb_extract, popup, g1t_extractor, extract_g1m

sys.stdout.reconfigure(encoding="utf-8")  # some names have japanese / greek characters


import time

start_time = time.time()  # start timer
### select game folder
# GAME_PATH = popup.select_folder()

GAME_PATH = r"C:\Program Files (x86)\Steam\steamapps\common\AOT3_Demo"
RELEASE_FOLDER = f"{GAME_PATH}/asset/fdata_trial/release"  # demo path, full game is probably asset/fdata/release

### which archive: root.rdb = game data, system.rdb = shaders, ui...
RDB_NAME = "root.rdb"

### after selection, select output folder
# OUTPUT = popup.select_folder()
OUTPUT = "output"
os.makedirs(OUTPUT, exist_ok=True)

### extract toc (names, types, where every file is)
TOC = rdb_extract.make_toc(RELEASE_FOLDER, RDB_NAME, OUTPUT)

### extract + decompress in one go, files land in output/<type>/<name>.<ext>
rdb_extract.extract_files(RELEASE_FOLDER, OUTPUT, TOC)

### g1t textures -> dds, output/dds/<type>/<name>.dds
# g1t_extractor.folder_extract(INPUT_FOLDER_PATH=OUTPUT, OUTPUT_FOLDER=f"{OUTPUT}/dds")

### ZM1G / _H1G models -> plain _M1G, output/g1m/<type>/<name>.g1m
# extract_g1m.extract_g1m_containers_in_folder(OUTPUT, f"{OUTPUT}/g1m")

end_time = time.time()  # end timer
print(f"Execution time: {end_time - start_time:.3f} seconds")
