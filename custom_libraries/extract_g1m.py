"""
Unpack AoT3 G1M model files into plain _M1G models.

AoT3 has 3 kinds of .g1m:
    _M1G    plain model, nothing to do
    ZM1G    compressed model: a G1M whose first chunk is COMP (chunk table, see chunk_table.py)
            -> decompress, remove the COMP chunk, magic becomes _M1G
    _H1G    container (characters), several complete _M1G models packed back to back
            -> cut every _M1G out

G1M header (24 bytes):
    magic (4) | version (4) | file size (4) | header size (4, 0x18) | unknown (4) | chunk count (4)
then chunks: magic (4) | version (4) | chunk size (4) | ...
"""

import os
import struct
from custom_libraries import chunk_table

G1M_HEADER_SIZE = 0x18


def read_g1m_header(data, offset=0):
    magic, version, file_size, header_size, unknown_value, chunk_count = struct.unpack_from("<4s4sIIII", data, offset)
    return magic, version, file_size, header_size, unknown_value, chunk_count


def is_complete_g1m(data, offset):
    ### walk the chunks, a real model ends exactly at its file size
    magic, version, file_size, header_size, unknown_value, chunk_count = read_g1m_header(data, offset)

    if header_size != G1M_HEADER_SIZE or offset + file_size > len(data):
        return False

    chunk_offset = offset + header_size
    for chunk in range(0, chunk_count):
        chunk_size = struct.unpack_from("<I", data, chunk_offset + 8)[0]
        if chunk_size == 0:
            return False
        chunk_offset += chunk_size

    return chunk_offset == offset + file_size


def decompress_zm1g(data):
    magic, version, file_size, header_size, unknown_value, chunk_count = read_g1m_header(data)

    ### first chunk is COMP
    ###   0x00 "PMOC" | 0x04 version | 0x08 chunk size | 0x0C piece size (64 KiB) | 0x10 decompressed size
    ###   0x14 unknown | 0x18 piece size | 0x1C last piece size | 0x20 piece count | 0x24 piece count
    ###   0x28 chunk table (piece count entries)
    comp_offset = header_size
    comp_size, piece_size, decompressed_size = struct.unpack_from("<III", data, comp_offset + 8)
    piece_count = struct.unpack_from("<I", data, comp_offset + 0x20)[0]

    pieces = chunk_table.read_chunk_table(data, comp_offset + 0x28, piece_count)
    decompressed = chunk_table.decompress_chunks(data, pieces)

    ### decompressed data is the whole model WITH the COMP chunk, rebuild it without
    chunks = decompressed[header_size + comp_size: decompressed_size]
    new_file_size = header_size + len(chunks)

    ### ZM1G chunk count only counts the chunks before the compressed part (COMP, G1MF, G1MS, G1MM),
    ### so count every chunk again by walking them
    real_chunk_count = 0
    chunk_offset = 0
    while chunk_offset < len(chunks):
        chunk_offset += struct.unpack_from("<I", chunks, chunk_offset + 8)[0]
        real_chunk_count += 1

    new_header = struct.pack("<4s4sIIII", b"_M1G", version, new_file_size, header_size, unknown_value, real_chunk_count)

    return new_header + chunks


def find_g1m_models(data):
    ### _H1G container: search every _M1G and keep the ones that are complete models
    models = []
    search_from = 0

    while True:
        offset = data.find(b"_M1G", search_from)
        if offset == -1 or offset + G1M_HEADER_SIZE > len(data):
            break

        if is_complete_g1m(data, offset):
            file_size = read_g1m_header(data, offset)[2]
            models.append(data[offset: offset + file_size])
            search_from = offset + file_size  # skip past this model
        else:
            search_from = offset + 4

    return models


def extract_g1m(G1M_FILE, OUTPUT_DIR):
    g1m_name = os.path.splitext(os.path.basename(G1M_FILE))[0]

    with open(G1M_FILE, "rb") as file:
        data = file.read()

    magic = data[:4]

    if magic == b"ZM1G":
        models = [decompress_zm1g(data)]
    elif magic == b"_H1G":
        models = find_g1m_models(data)
    else:
        return 0  # plain _M1G, already usable

    os.makedirs(OUTPUT_DIR, exist_ok=True)

    for i, model in enumerate(models):
        # one model -> name.g1m, more -> name_0.g1m, name_1.g1m...
        model_name = f"{g1m_name}.g1m" if len(models) == 1 else f"{g1m_name}_{i}.g1m"

        with open(f"{OUTPUT_DIR}/{model_name}", "wb") as output_file:
            output_file.write(model)

        print(f"  {model_name}  ({len(model)} bytes, from {magic.decode()})")

    return len(models)


def extract_g1m_containers_in_folder(input_dir, OUTPUT_DIR):
    """give the extracted folder, every ZM1G / _H1G .g1m gets unpacked, output keeps the type folders"""
    model_count = 0

    for root, dirs, files in os.walk(input_dir):
        if os.path.abspath(root).startswith(os.path.abspath(OUTPUT_DIR)):
            continue  # do not walk into our own output

        for name in files:
            if name.endswith(".g1m"):
                type_folder = os.path.relpath(root, input_dir)
                model_count += extract_g1m(os.path.join(root, name), os.path.join(OUTPUT_DIR, type_folder))

    print(f"\nDone. {model_count} models in {OUTPUT_DIR}")
