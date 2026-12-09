//! Numbers the distinct characters of a string 0, 1, 2, … in order of first appearance.
//!
//! ASCII goes through a flat table; everything else through a small open-addressing map.

const NONE: u32 = u32::MAX;

pub struct CharIds {
    ascii: [u32; 128],
    keys: Vec<u32>,
    ids: Vec<u32>,
    used: usize,
    /// The character behind each id.
    chars: Vec<char>,
}

impl Default for CharIds {
    fn default() -> Self {
        CharIds { ascii: [NONE; 128], keys: vec![NONE; 64], ids: vec![0; 64], used: 0, chars: Vec::new() }
    }
}

impl CharIds {
    pub fn len(&self) -> usize {
        self.chars.len()
    }

    pub fn is_empty(&self) -> bool {
        self.chars.is_empty()
    }

    /// The characters in id order.
    pub fn chars(&self) -> &[char] {
        &self.chars
    }

    /// Slot of `code`, or the empty slot where it would go. The map is never more than half full.
    #[inline]
    fn slot(&self, code: u32) -> usize {
        let mask = self.keys.len() - 1;
        let mut slot = (u64::from(code).wrapping_mul(0x9E37_79B9_7F4A_7C15) >> 40) as usize & mask;
        while self.keys[slot] != code && self.keys[slot] != NONE {
            slot = (slot + 1) & mask;
        }
        slot
    }

    #[inline]
    pub fn get(&self, c: char) -> Option<u32> {
        let code = c as u32;
        if code < 128 {
            let id = self.ascii[code as usize];
            return (id != NONE).then_some(id);
        }
        let slot = self.slot(code);
        (self.keys[slot] == code).then(|| self.ids[slot])
    }

    #[inline]
    fn get_or_insert(&mut self, c: char) -> u32 {
        let code = c as u32;
        if code < 128 {
            if self.ascii[code as usize] == NONE {
                self.ascii[code as usize] = self.chars.len() as u32;
                self.chars.push(c);
            }
            return self.ascii[code as usize];
        }
        let slot = self.slot(code);
        if self.keys[slot] == code {
            return self.ids[slot];
        }
        let id = self.chars.len() as u32;
        self.chars.push(c);
        self.keys[slot] = code;
        self.ids[slot] = id;
        self.used += 1;
        if self.used * 2 > self.keys.len() {
            self.grow();
        }
        id
    }

    fn grow(&mut self) {
        let capacity = self.keys.len() * 2;
        let keys = std::mem::replace(&mut self.keys, vec![NONE; capacity]);
        let ids = std::mem::replace(&mut self.ids, vec![0; capacity]);
        for (code, id) in keys.into_iter().zip(ids) {
            if code != NONE {
                let slot = self.slot(code);
                self.keys[slot] = code;
                self.ids[slot] = id;
            }
        }
    }

    /// Ids of the characters of `text`, numbering the new ones as they come.
    pub fn number(&mut self, text: &str) -> Vec<u32> {
        if text.is_ascii() {
            text.bytes().map(|byte| self.get_or_insert(byte as char)).collect()
        } else {
            text.chars().map(|c| self.get_or_insert(c)).collect()
        }
    }

    /// Ids of the characters of `text`, `absent` for the ones never numbered.
    pub fn lookup(&self, text: &str, absent: u32) -> Vec<u32> {
        if text.is_ascii() {
            text.bytes().map(|byte| self.ascii[byte as usize]).map(|id| if id == NONE { absent } else { id }).collect()
        } else {
            text.chars().map(|c| self.get(c).unwrap_or(absent)).collect()
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn numbers_in_order_of_first_appearance() {
        let mut ids = CharIds::default();
        assert_eq!(ids.number("abca"), [0, 1, 2, 0]);
        assert_eq!(ids.number("zaé\u{1F600}é"), [3, 0, 4, 5, 4]);
        assert_eq!(ids.chars(), ['a', 'b', 'c', 'z', 'é', '\u{1F600}']);
        assert_eq!(ids.lookup("éxa\u{1F601}\u{0}", 99), [4, 99, 0, 99, 99]);
        assert_eq!(ids.lookup("cab?", 99), [2, 0, 1, 99]);
        assert_eq!(ids.len(), 6);
    }

    #[test]
    fn survives_growth_with_every_kind_of_character() {
        // Every 37th code point: enough to grow the map many times.
        let text: String = (0..=0x10FFFFu32).step_by(37).filter_map(char::from_u32).collect();
        let mut ids = CharIds::default();
        let numbered = ids.number(&text);
        assert!(numbered.iter().copied().eq(0..numbered.len() as u32));
        assert_eq!(ids.lookup(&text, NONE), numbered);
        assert_eq!(ids.chars().iter().collect::<String>(), text);
        // A code point between two numbered ones is unknown.
        assert_eq!(ids.get('\u{1}'), None);
        assert_eq!(ids.get(char::from_u32(0x10FFFF - 1).unwrap()), None);
    }
}
