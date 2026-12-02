"""
AoT3 (KTGL2 engine) archive reader.

AoT3 uses the RDB system, everything is in:
    <game>/asset/fdata_trial/release/        (demo, full game is probably fdata/release)

    root.rdb   / system.rdb      -> table of contents, one "IDRK" record per file
    root.rdx   / system.rdx      -> turns a container number into a .fdata file name
    0x????????.fdata             -> big containers, the real file data lives here
    data/??/0x????????.file      -> loose files (big sound streams), one file per entry
    <lang>/ and *.lang           -> localized texture overrides (not handled here)

How one file is pulled out:
    1. read its IDRK record in the .rdb  -> ktid (file id), type, size, location
    2. the location says: container number + offset, or "loose file"
    3. container number -> .rdx -> 0x????????.fdata
    4. at that offset in the .fdata there is another IDRK record, the file data is at its end
    5. if compressed, the data is a list of zlib chunks (16 KiB each when decompressed)

Names: the .rdb has a "name database" (_RNK) entry whose ktid == the rdb's own ktid.
It maps every file ktid to its real name and type name.

Everything here was verified against the AoT3 demo (73292 entries in root.rdb, 0 bad reads).
"""

import struct
import os
import csv
import re
import zlib
import shutil
from concurrent.futures import ThreadPoolExecutor

########################
"""
processes to run, recommended for 4 on Gen 3 NVME's. There is too much RW operations performing.
you lose performance if you add more threads
"""

USE_CORES = 4
CORE_OVERRIDE = True

if (CORE_OVERRIDE == True):
    # also verify if you have that many avaliable for processing
    if os.cpu_count() >= USE_CORES:
        CORES = USE_CORES
    else:
        print(f"Insufficient amount of threads avaliable than override. Using {os.cpu_count()} threads instead.")
        CORES = os.cpu_count()
else:
    CORES = os.cpu_count()

KEEP_FREE_GB = 5  # extraction will not start if it would leave less than this much free space

########################
# format constants
########################

IDRK_HEADER_SIZE     = 0x30        # every IDRK record (in .rdb, .fdata and .file) starts with 48 bytes
FLAG_COMPRESSED      = 0x00400000  # data is a list of zlib chunks
LOCATION_LOOSE_FILE  = 0x08        # bit in location byte 1: file lives in data/??/0x????????.file
LOCATION_LONG_OFFSET = 17          # location size when the offset needs more than 32 bits (fdata over 4 GB)
READ_BLOCK_SIZE      = 1024 * 1024 # uncompressed files are copied in 1 MB blocks

TOC_COLUMNS = ["entry", "file_ktid", "type_ktid", "type_name", "name", "file_name", "extension",
               "container", "offset", "file_size", "compressed", "available"]


def read_rdx(RDX_FILE):
    ### .rdx is a list of 8 byte rows: container number, FF FF, fdata hash
    ### fdata hash is the .fdata file name, eg. 0x004cd1fe.fdata
    fdata_names = {}

    with open(RDX_FILE, "rb") as file:
        data = file.read()

    for row in range(0, len(data) // 8):
        container_number, always_ffff, fdata_hash = struct.unpack_from("<HHI", data, 8 * row)
        fdata_names[container_number] = f"0x{fdata_hash:08x}.fdata"

    return fdata_names


def read_rdb(RDB_FILE):
    with open(RDB_FILE, "rb") as file:
        data = file.read()

    ### rdb header (normally 32 bytes)
    magic, version, header_size, platform, file_entries, rdb_ktid = struct.unpack_from("<4s4sIIII", data, 0)

    if magic != b"_DRK":
        print(f"NOT AN RDB FILE: {RDB_FILE}")
        return None

    # rest of the header is a folder name, "data/", this is where loose .file files live
    loose_folder = data[0x18:header_size].split(b"\x00")[0].decode("ascii")

    print(f"There are {file_entries} entries in this RDB. RDB ktid: 0x{rdb_ktid:08x}")

    ### after the header, one IDRK record per file
    entries = []
    offset = header_size

    for entry in range(0, file_entries):
        (entry_magic, entry_version,
         entry_size,      # whole record size
         location_size,   # last bytes of the record say where the file is stored
         file_size,       # decompressed size
         unknown_value,   # changes per type, not needed
         file_ktid,       # file id (hash)
         type_ktid,       # file type id (hash)
         flags) = struct.unpack_from("<4s4sQQQIIII", data, offset)

        location = data[offset + entry_size - location_size: offset + entry_size]

        entries.append({
            "entry": entry,
            "file_ktid": file_ktid,
            "type_ktid": type_ktid,
            "file_size": file_size,
            "flags": flags,
            "location": location,
        })

        offset += (entry_size + 3) & ~3  # records are aligned to 4 bytes

    return rdb_ktid, loose_folder, entries


def decode_location(location, file_ktid, fdata_names, loose_folder):
    ### location layout (13 bytes):
    ###   01 | kind | offset (4) | stored size (4) | container number (2) | 00
    ### long location (17 bytes), for offsets past 4 GB:
    ###   01 | kind | offset high (4, top bit set as marker) | offset low (4) | stored size (4) | container number (2) | 00
    storage_kind = location[1]

    if storage_kind & LOCATION_LOOSE_FILE:
        # loose file, path is built from the ktid, last byte of ktid is the sub folder
        last_byte = file_ktid & 0xFF
        return f"{loose_folder}{last_byte:02x}/0x{file_ktid:08x}.file", 0

    if len(location) == LOCATION_LONG_OFFSET:
        offset_high, offset_low, stored_size, container_number = struct.unpack_from("<IIIH", location, 2)
        offset_high = offset_high & 0x7FFFFFFF  # remove marker bit
        offset = (offset_high << 32) | offset_low
    else:
        offset, stored_size, container_number = struct.unpack_from("<IIH", location, 2)

    return fdata_names[container_number], offset


def read_entry_data(CONTAINER_FILE, start_byte):
    """gives back the decompressed file data piece by piece, so big files never sit fully in memory"""
    with open(CONTAINER_FILE, "rb") as file:
        file.seek(start_byte)

        ### IDRK record inside the .fdata / .file
        header = file.read(IDRK_HEADER_SIZE)
        (magic, version,
         entry_size,     # whole record size
         stored_size,    # size of data as stored (compressed size)
         file_size,      # decompressed size
         unknown_value,
         file_ktid, type_ktid, flags) = struct.unpack("<4s4sQQQIIII", header)

        if magic != b"IDRK":
            raise ValueError(f"no IDRK at {start_byte} in {CONTAINER_FILE}")

        ### file data sits at the END of the record, small parameters before it are skipped
        data_start = start_byte + entry_size - stored_size
        file.seek(data_start)

        if flags & FLAG_COMPRESSED:
            ### chunk list:
            ###   chunk size (2) | 8 unknown bytes (probably checksum) | zlib data (chunk size)
            ###   ... repeats until chunk size is 00 00
            while True:
                chunk_size = struct.unpack("<H", file.read(2))[0]

                if chunk_size == 0:
                    break

                file.read(8)  # unknown, skipped
                yield zlib.decompress(file.read(chunk_size))
        else:
            ### not compressed, copy as is
            remaining = stored_size
            while remaining > 0:
                piece = file.read(min(remaining, READ_BLOCK_SIZE))
                remaining -= len(piece)
                yield piece


def read_name_database(RELEASE_FOLDER, rdb_ktid, entries, fdata_names, loose_folder):
    ### name database is the entry with the same ktid as the rdb itself
    names = {}

    name_entry = next((entry for entry in entries if entry["file_ktid"] == rdb_ktid), None)
    if name_entry is None:
        print("No name database found, files will be named by ktid.")
        return names

    container, offset = decode_location(name_entry["location"], rdb_ktid, fdata_names, loose_folder)
    data = b"".join(read_entry_data(f"{RELEASE_FOLDER}/{container}", offset))

    ### _RNK header
    magic, version, header_size, platform, record_count = struct.unpack_from("<4s4sIII", data, 0)

    ### IRNK records: ktid + list of strings
    ###   [0] = file name, eg. R_G1T［MPR_Rumble_Stage_rb_mikasahouse_06_wd_kidsalb］
    ###   [1] = type name, eg. TypeInfo::Resource::KTGL::StreamingTexContext
    ###   rest = extra info, not needed
    offset = header_size

    for record in range(0, record_count):
        record_magic, record_version, record_size, ktid, string_count = struct.unpack_from("<4s4sIII", data, offset)
        string_offsets = struct.unpack_from(f"<{string_count}I", data, offset + 20)  # relative to record start

        strings = []
        for string_offset in string_offsets:
            string_start = offset + string_offset
            string_end = data.find(b"\x00", string_start)
            strings.append(data[string_start:string_end].decode("utf-8"))

        file_name = strings[0]
        type_name = strings[1] if string_count > 1 else ""
        names[ktid] = (file_name, type_name)

        offset += (record_size + 3) & ~3

    print(f"Name database: {len(names)} names")
    return names


def make_file_name(name):
    ### game names look like: R_G1T［MPR_Rumble_Stage_rb_mikasahouse_06_wd_kidsalb］
    ###   R_G1T  = resource tag, used as the extension (g1t)
    ###   ［...］ = the real name, fullwidth brackets turned into normal text
    ### some names already have their own extension: Layout_0300_00_hud_2d.effect.kidsscndb
    tag_match = re.match(r"R_([A-Z0-9]+)", name)

    clean_name = name[tag_match.end():] if tag_match else name
    clean_name = clean_name.replace("］［", "__").replace("［", "").replace("］", "").replace("－", "-")
    clean_name = re.sub(r'[<>:"/\\|?*]', "_", clean_name)  # characters windows does not allow

    own_extension = os.path.splitext(clean_name)[1][1:]
    if own_extension:
        return clean_name, own_extension

    extension = tag_match.group(1).lower() if tag_match else "bin"
    return f"{clean_name}.{extension}", extension


def make_toc(RELEASE_FOLDER, RDB_NAME, OUTPUT_PATH):
    TOC_PATH = f"{OUTPUT_PATH}/toc"
    os.makedirs(TOC_PATH, exist_ok=True)

    rdb_stem = os.path.splitext(RDB_NAME)[0]  # root
    TOC_FILE = f"{TOC_PATH}/{rdb_stem}_toc.csv"

    ### read rdb, rdx, names
    rdb_ktid, loose_folder, entries = read_rdb(f"{RELEASE_FOLDER}/{RDB_NAME}")
    fdata_names = read_rdx(f"{RELEASE_FOLDER}/{rdb_stem}.rdx")
    names = read_name_database(RELEASE_FOLDER, rdb_ktid, entries, fdata_names, loose_folder)

    ### write csv (open in excel or search it to find files)
    available_count = 0

    with open(TOC_FILE, "w", newline="", encoding="utf-8") as WRITE_TOC_FILE:
        writer = csv.DictWriter(WRITE_TOC_FILE, fieldnames=TOC_COLUMNS)
        writer.writeheader()

        for entry in entries:
            file_ktid = entry["file_ktid"]
            type_ktid = entry["type_ktid"]

            name, type_name = names.get(file_ktid, (f"0x{file_ktid:08x}", f"0x{type_ktid:08x}"))
            file_name, extension = make_file_name(name)
            container, offset = decode_location(entry["location"], file_ktid, fdata_names, loose_folder)

            # demo does not ship every container, so some entries point to missing files
            available = os.path.exists(f"{RELEASE_FOLDER}/{container}")
            available_count += available

            writer.writerow({
                "entry": entry["entry"],
                "file_ktid": f"0x{file_ktid:08x}",
                "type_ktid": f"0x{type_ktid:08x}",
                "type_name": type_name,
                "name": name,
                "file_name": file_name,
                "extension": extension,
                "container": container,
                "offset": offset,
                "file_size": entry["file_size"],
                "compressed": bool(entry["flags"] & FLAG_COMPRESSED),
                "available": available,
            })

    print(f"TOC written: {TOC_FILE} ({available_count}/{len(entries)} files available)")
    return TOC_FILE


def select_files(TOC_FILE, NAME_CONTAINS="", MAX_FILES=0):
    ### pick available rows from toc, empty filter = everything
    selected = []

    with open(TOC_FILE, "r", encoding="utf-8") as toc:
        for row in csv.DictReader(toc):
            if row["available"] != "True":
                continue
            if NAME_CONTAINS.lower() not in row["name"].lower():
                continue

            selected.append(row)

            if MAX_FILES and len(selected) >= MAX_FILES:
                break

    return selected


def output_file_path(OUTPUT_PATH, row):
    ### output/<type>/<name>.<ext>, eg. output/StreamingTexContext/MPR_Rumble_..._kidsalb.g1t
    type_folder = row["type_name"].split("::")[-1]
    return f"{OUTPUT_PATH}/{type_folder}/{row['file_name']}"


def is_already_extracted(OUTPUT_PATH, row):
    OUTPUT_FILE = output_file_path(OUTPUT_PATH, row)
    return os.path.exists(OUTPUT_FILE) and os.path.getsize(OUTPUT_FILE) == int(row["file_size"])


def extract_files(RELEASE_FOLDER, OUTPUT_PATH, TOC_FILE):
    ### step 1: every available file in the toc
    work_items = select_files(TOC_FILE)

    ## skip files already extracted on a previous run
    work_items = [row for row in work_items if not is_already_extracted(OUTPUT_PATH, row)]

    total_bytes = sum(int(row["file_size"]) for row in work_items)
    print(f"Selected {len(work_items)} files, {total_bytes / 1024 ** 2:.1f} MB")

    if not work_items:
        return 0

    ### step 2: check free space before writing anything
    os.makedirs(OUTPUT_PATH, exist_ok=True)
    free_bytes = shutil.disk_usage(OUTPUT_PATH).free
    keep_free_bytes = KEEP_FREE_GB * 1024 ** 3

    if free_bytes - total_bytes < keep_free_bytes:
        print(f"NOT ENOUGH SPACE: need {total_bytes / 1024 ** 3:.2f} GB, free {free_bytes / 1024 ** 3:.2f} GB, "
              f"keeping {KEEP_FREE_GB} GB free. Narrow the filters.")
        return 0

    ### step 3: extract
    def extract_one(row):
        OUTPUT_FILE = output_file_path(OUTPUT_PATH, row)
        os.makedirs(os.path.dirname(OUTPUT_FILE), exist_ok=True)

        try:
            with open(OUTPUT_FILE, "wb") as out:
                for piece in read_entry_data(f"{RELEASE_FOLDER}/{row['container']}", int(row["offset"])):
                    out.write(piece)
        except (OSError, ValueError, zlib.error, struct.error) as error:
            print(f"FAILED {row['entry']} {row['name']}: {error}")
            if os.path.exists(OUTPUT_FILE):
                os.remove(OUTPUT_FILE)  # do not leave half written files
            return False

        print(f"{row['entry']} : {row['file_name']}")
        return True

    with ThreadPoolExecutor(max_workers=CORES) as pool:
        results = list(pool.map(extract_one, work_items))

    extracted_count = sum(results)
    print(f"Extracted {extracted_count}/{len(work_items)} files into {OUTPUT_PATH}")
    return extracted_count
