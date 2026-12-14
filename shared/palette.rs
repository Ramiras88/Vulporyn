const FG: u32 = 0xdce3f2;
const BG: u32 = 0x101421;
const ANSI: [u32; 16] = [
    0x202431, 0xe06c75, 0x98c379, 0xe5c07b, 0x61afef, 0xc678dd, 0x56b6c2, 0xc8cfdf, 0x687187,
    0xff858e, 0xb5e890, 0xffda93, 0x86c5ff, 0xe49afa, 0x7adce6, 0xffffff,
];
pub fn dim(c: u32) -> u32 {
    (c >> 1) & 0x7f7f7f
}
pub fn palette(i: usize) -> u32 {
    match i {
        0..=15 => ANSI[i],
        16..=231 => {
            let j = i - 16;
            let level = [0, 95, 135, 175, 215, 255];
            level[j / 36] << 16 | level[j / 6 % 6] << 8 | level[j % 6]
        }
        232..=255 => (8 + 10 * (i as u32 - 232)) * 0x010101,
        257 => BG,
        259..=266 => dim(ANSI[i - 259]),
        268 => dim(FG),
        _ => FG,
    }
}
pub fn terminal_fill(index: usize, fg: u32, bg: u32) -> (u32, u32) {
    let fill = match index {
        4 => 0x1a2a42,
        6 => 0x225661,
        12 => 0x284465,
        14 => 0x296571,
        _ => return (fg, bg),
    };
    let ink = if fg == bg {
        fill
    } else if fg == ANSI[0] || fg == 0 || fg == BG {
        0xe1f0ef
    } else {
        fg
    };
    (ink, fill)
}

#[test]
fn dark_panels_keep_contrast() {
    for (i, fill) in [(4, 0x1a2a42), (6, 0x225661), (12, 0x284465), (14, 0x296571)] {
        assert_eq!(terminal_fill(i, 0, palette(i)), (0xe1f0ef, fill));
        assert_eq!(terminal_fill(i, palette(i), palette(i)), (fill, fill));
    }
    assert_eq!(terminal_fill(1, 0, 0x123456), (0, 0x123456));
    assert_eq!(palette(231), 0xffffff);
}
