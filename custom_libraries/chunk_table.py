"""
KTGL "chunk table" compression, used inside streaming G1T textures (version 6600) and ZM1G models.

data is cut into pieces of 64 KiB, a table says where each piece is stored:
    offset (4) | stored size (4)        offsets are from the start of the file

a piece is either:
    compressed: zlib size (4) | zlib data       -> stored size = zlib size + 4
    raw:        the bytes as they are           (small tail mipmaps, first piece of a ZM1G)
"""

import struct
import zlib


def read_chunk_table(data, table_offset, piece_count):
    chunk_table = []

    for piece in range(0, piece_count):
        offset, stored_size = struct.unpack_from("<II", data, table_offset + 8 * piece)
        chunk_table.append((offset, stored_size))

    return chunk_table


def decompress_chunks(data, chunk_table):
    pieces = []

    for offset, stored_size in chunk_table:
        piece = data[offset: offset + stored_size]

        # compressed pieces start with their own zlib size
        is_compressed = stored_size > 4 and struct.unpack_from("<I", piece, 0)[0] == stored_size - 4

        if is_compressed:
            pieces.append(zlib.decompress(piece[4:]))
        else:
            pieces.append(piece)

    return b"".join(pieces)
