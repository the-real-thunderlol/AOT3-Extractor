"""
Convert AoT3 G1T texture files into DDS.

G1T versions seen in AoT3:
    0600 / 1600 / 4600 / 5600   texture data stored as is after the texture header
    6600                        streaming texture, data is zlib compressed (see chunk_table.py)

texture header (8 bytes):
    [0] high 4 bits = mipmap count
    [1] texture type (format)
    [2] low 4 bits = width as power of 2, high 4 bits = height as power of 2
    [3] low 4 bits = depth as power of 2 (volume textures, 0 = normal 2D)
    [4:8] flags, if (flags >> 24) & 0x10 an extra header follows:
        size (4) | unknown (4) | info (4)
        info low byte >> 4 = array count (0 = 1)
        info >> 24 == 1    = sRGB
"""

import struct
import os
from custom_libraries import chunk_table

STREAM_MAGIC = b"0000"  # streaming block inside 6600 textures


def show_data(data):
    hex_str = " ".join(f"{b:02x}" for b in data)
    ascii_str = "".join(chr(b) if 32 <= b < 127 else "." for b in data)
    print(f"{hex_str}  |  {ascii_str}")


#################################################################################
# DDS header constants
#################################################################################

DDS_MAGIC = b'DDS '

# DDS flags
DDSD_CAPS        = 0x1
DDSD_HEIGHT      = 0x2
DDSD_WIDTH       = 0x4
DDSD_PITCH       = 0x8
DDSD_PIXELFORMAT = 0x1000
DDSD_MIPMAPCOUNT = 0x20000
DDSD_LINEARSIZE  = 0x80000
DDSD_DEPTH       = 0x800000

# Pixel format flags
DDPF_ALPHAPIXELS = 0x1
DDPF_FOURCC      = 0x4
DDPF_RGB         = 0x40

# Caps
DDSCAPS_COMPLEX = 0x8
DDSCAPS_TEXTURE = 0x1000
DDSCAPS_MIPMAP  = 0x400000
DDSCAPS2_VOLUME = 0x200000

# DX10 header resource dimension
D3D10_RESOURCE_DIMENSION_TEXTURE2D = 3
D3D10_RESOURCE_DIMENSION_TEXTURE3D = 4


#################################################################################
# G1T texture type to DDS format mapping
# type byte -> (fourcc, is_block_compressed, size, dxgi_format, dxgi_format_srgb)
#   block compressed: size = bytes per 4x4 block
#   uncompressed:     size = bytes per pixel
#   fourcc None = needs the DX10 header
#################################################################################

g1t_format_map = {
    0x01: (None,    False, 4,  87, 91),   # BGRA8
    0x02: (None,    False, 4,  28, 29),   # RGBA8
    0x03: (None,    False, 8,  10, 10),   # RGBA16 float
    0x04: (None,    False, 16,  2,  2),   # RGBA32 float
    0x06: (b'DXT1', True,  8,  71, 72),   # BC1
    0x08: (b'DXT5', True,  16, 77, 78),   # BC3
    0x09: (b'ATI1', True,  8,  80, 80),   # BC4
    0x0A: (b'ATI2', True,  16, 83, 83),   # BC5
    0x10: (b'DXT1', True,  8,  71, 72),   # BC1
    0x12: (b'DXT5', True,  16, 77, 78),   # BC3
    0x59: (b'DXT1', True,  8,  71, 72),   # BC1
    0x5A: (b'DXT3', True,  16, 74, 75),   # BC2
    0x5B: (b'DXT5', True,  16, 77, 78),   # BC3
    0x5C: (b'ATI1', True,  8,  80, 80),   # BC4
    0x5D: (b'ATI2', True,  16, 83, 83),   # BC5
    0x5E: (None,    True,  16, 95, 95),   # BC6H (HDR)
    0x5F: (None,    True,  16, 98, 99),   # BC7
}

# uncompressed formats that a plain DDS header can describe with color masks
g1t_mask_map = {
    0x01: (0x00FF0000, 0x0000FF00, 0x000000FF, 0xFF000000),  # BGRA
    0x02: (0x000000FF, 0x0000FF00, 0x00FF0000, 0xFF000000),  # RGBA
}


#################################################################################
# DDS functions
#################################################################################

def expected_data_size(texture):
    ### size of all mipmaps of all array slices, used to check the texture was read right
    fourcc, is_block, size_val, dxgi, dxgi_srgb = g1t_format_map[texture["type"]]
    total = 0

    for mip in range(0, texture["mipmaps"]):
        mip_width  = max(1, texture["width"] >> mip)
        mip_height = max(1, texture["height"] >> mip)
        mip_depth  = max(1, texture["depth"] >> mip)

        if is_block:
            total += max(1, (mip_width + 3) // 4) * max(1, (mip_height + 3) // 4) * size_val * mip_depth
        else:
            total += mip_width * mip_height * size_val * mip_depth

    return total * texture["array_count"]


def build_dds(texture):
    fourcc, is_block, size_val, dxgi, dxgi_srgb = g1t_format_map[texture["type"]]

    width, height, depth = texture["width"], texture["height"], texture["depth"]
    mipmaps = texture["mipmaps"]

    # plain header works for single textures that have a fourcc or color masks
    # (sRGB is written as the normal format, nothing is lost and File Explorer can show it)
    has_plain_format = fourcc is not None or texture["type"] in g1t_mask_map
    use_dx10 = not has_plain_format or texture["array_count"] > 1

    # flags
    flags = DDSD_CAPS | DDSD_HEIGHT | DDSD_WIDTH | DDSD_PIXELFORMAT
    caps = DDSCAPS_TEXTURE
    caps2 = 0

    if mipmaps > 1:
        flags |= DDSD_MIPMAPCOUNT
        caps |= DDSCAPS_MIPMAP | DDSCAPS_COMPLEX

    if depth > 1:
        flags |= DDSD_DEPTH
        caps |= DDSCAPS_COMPLEX
        caps2 |= DDSCAPS2_VOLUME

    # pitchOrLinearSize
    if is_block:
        flags |= DDSD_LINEARSIZE
        pitch_or_linear = max(1, (width + 3) // 4) * max(1, (height + 3) // 4) * size_val
    else:
        flags |= DDSD_PITCH
        pitch_or_linear = width * size_val

    # pixel format (32 bytes)
    if use_dx10:
        pixel_format = struct.pack("<IIIIIIII", 32, DDPF_FOURCC, struct.unpack("<I", b'DX10')[0], 0, 0, 0, 0, 0)
    elif fourcc is not None:
        pixel_format = struct.pack("<IIIIIIII", 32, DDPF_FOURCC, struct.unpack("<I", fourcc)[0], 0, 0, 0, 0, 0)
    else:
        r_mask, g_mask, b_mask, a_mask = g1t_mask_map[texture["type"]]
        pixel_format = struct.pack("<IIIIIIII",
            32, DDPF_RGB | DDPF_ALPHAPIXELS,
            0,   # no fourcc
            32,  # 32 bits per pixel
            r_mask, g_mask, b_mask, a_mask
        )

    # reserved (11 ints = 44 bytes)
    reserved = b'\x00' * 44

    # main header (124 bytes)
    header = struct.pack("<IIIIIII",
        124,                # dwSize
        flags,              # dwFlags
        height,             # dwHeight
        width,              # dwWidth
        pitch_or_linear,    # dwPitchOrLinearSize
        depth if depth > 1 else 0,  # dwDepth
        mipmaps,            # dwMipMapCount
    )
    header += reserved
    header += pixel_format
    header += struct.pack("<IIIII",
        caps,               # dwCaps
        caps2,              # dwCaps2
        0, 0, 0             # dwCaps3, dwCaps4, dwReserved2
    )

    result = DDS_MAGIC + header

    # DX10 extended header for BC6H / BC7 / float formats / texture arrays
    if use_dx10:
        dimension = D3D10_RESOURCE_DIMENSION_TEXTURE3D if depth > 1 else D3D10_RESOURCE_DIMENSION_TEXTURE2D
        dx10_header = struct.pack("<IIIII",
            dxgi_srgb if texture["is_srgb"] else dxgi,
            dimension,
            0,                          # miscFlag
            texture["array_count"],     # arraySize
            0                           # miscFlags2
        )
        result += dx10_header

    return result


def save_as_dds(texture, output_path):
    if texture["type"] not in g1t_format_map:
        print(f"Unknown texture type: 0x{texture['type']:02X}")
        return False

    with open(output_path, "wb") as out:
        out.write(build_dds(texture))
        out.write(texture["pixel_data"])

    return True


#################################################################################
# G1T reading
#################################################################################

def read_pixel_data(data, data_start, data_end):
    ### normal textures: pixels are right after the headers
    if data[data_start:data_start + 4] != STREAM_MAGIC:
        return data[data_start:data_end]

    ### streaming textures (6600): a "0000" block, then compressed pieces
    ###   0x00 "0000" | 0x04 block size | 0x08 unknown | 0x0C piece size (64 KiB) | 0x10 unknown
    ###   0x14 compressed piece count | ... | 0x20 raw tail size | ... mipmap info ...
    ###   last bytes of the block: chunk table, compressed pieces + 1 raw tail (small mipmaps)
    block_size, unknown_value, piece_size, unknown_value_2, piece_count = struct.unpack_from("<IIIII", data, data_start + 4)

    table_offset = data_start + block_size - (piece_count + 1) * 8
    pieces = chunk_table.read_chunk_table(data, table_offset, piece_count + 1)

    return chunk_table.decompress_chunks(data, pieces)


def read_g1t(INPUT_PATH):
    with open(INPUT_PATH, "rb") as file:
        data = file.read()

    # G1T header (28 bytes)
    magic, version, total_size, offset_table_address, total_textures, platform, extra_value = struct.unpack_from("<4s4sIIIII", data, 0)

    if magic != b"GT1G":
        print(f"NOT A G1T FILE: {INPUT_PATH}")
        return []

    ### after the header: one flag per texture (normal map / mipmap / noise...), not needed
    ### GET OFFSETS OF TEXTURES, relative to offset_table_address
    offsets = []
    for z in range(0, total_textures):
        relative_offset = struct.unpack_from("<I", data, offset_table_address + 4 * z)[0]
        offsets.append(offset_table_address + relative_offset)

    textures = []

    for z in range(0, total_textures):
        texture_start = offsets[z]
        texture_end = offsets[z + 1] if z < total_textures - 1 else total_size

        # base header (8 bytes)
        mipmap_byte, texture_type, dim_byte, depth_byte, flags = struct.unpack_from("<BBBBI", data, texture_start)

        mipmap_count = mipmap_byte >> 4
        width  = 2 ** (dim_byte & 0x0F)  # last 4 bits
        height = 2 ** (dim_byte >> 4)    # first 4 bits
        depth  = 2 ** (depth_byte & 0x0F)

        # check for extra header
        skip = 8
        array_count = 1
        is_srgb = False

        if (flags >> 24) & 0x10:
            extra_header_size, extra_unknown, extra_info = struct.unpack_from("<III", data, texture_start + 8)

            array_count = max(1, (extra_info & 0xFF) >> 4)
            is_srgb = (extra_info >> 24) == 0x01

            skip = 8 + extra_header_size

        pixel_data = read_pixel_data(data, texture_start + skip, texture_end)

        textures.append({
            "type": texture_type,
            "width": width,
            "height": height,
            "depth": depth,
            "mipmaps": mipmap_count,
            "array_count": array_count,
            "is_srgb": is_srgb,
            "pixel_data": pixel_data,
        })

    return textures


#################################################################################
# G1T extraction
#################################################################################

def g1t_extract(INPUT_PATH, OUTPUT_FOLDER):
    os.makedirs(OUTPUT_FOLDER, exist_ok=True)

    g1t_name = os.path.splitext(os.path.basename(INPUT_PATH))[0]
    textures = read_g1t(INPUT_PATH)

    for z, texture in enumerate(textures):
        # one texture -> name.dds, more -> name_0.dds, name_1.dds...
        dds_name = f"{g1t_name}.dds" if len(textures) == 1 else f"{g1t_name}_{z}.dds"

        if texture["type"] in g1t_format_map and len(texture["pixel_data"]) != expected_data_size(texture):
            print(f"  size mismatch {dds_name}: {len(texture['pixel_data'])} vs {expected_data_size(texture)}")

        print(f"{dds_name}: {texture['width']}x{texture['height']} type=0x{texture['type']:02X} "
              f"mipmaps={texture['mipmaps']} array={texture['array_count']} depth={texture['depth']} srgb={texture['is_srgb']}")

        save_as_dds(texture, os.path.join(OUTPUT_FOLDER, dds_name))


def folder_extract(INPUT_FOLDER_PATH, OUTPUT_FOLDER):
    """give the extracted folder, every .g1t inside gets converted, output keeps the type folders"""
    for root, dirs, files in os.walk(INPUT_FOLDER_PATH):
        if os.path.abspath(root).startswith(os.path.abspath(OUTPUT_FOLDER)):
            continue  # do not walk into our own output

        for name in files:
            if name.endswith(".g1t"):
                INPUT_PATH = os.path.join(root, name)
                type_folder = os.path.relpath(root, INPUT_FOLDER_PATH)
                g1t_extract(INPUT_PATH, os.path.join(OUTPUT_FOLDER, type_folder))
