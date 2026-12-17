//! The ask field's editing, OS-neutral: the text, the caret and the
//! selection, in byte offsets that are always on a char boundary. The window
//! draws it with DirectWrite and turns keys and clicks into these calls.

#[derive(Debug, Clone, Default, PartialEq)]
pub struct Field {
    text: String,
    caret: usize,
    /// The other end of the selection, when there is one.
    anchor: Option<usize>,
}

/// Longest request the field takes: the brain caps a typed task far above this.
pub const MAX_CHARS: usize = 2000;

impl Field {
    pub fn text(&self) -> &str {
        &self.text
    }
    pub fn caret(&self) -> usize {
        self.caret
    }
    pub fn is_empty(&self) -> bool {
        self.text.is_empty()
    }

    /// The selected byte range, start before end; None when nothing is selected.
    pub fn selection(&self) -> Option<(usize, usize)> {
        let a = self.anchor?;
        (a != self.caret).then(|| (a.min(self.caret), a.max(self.caret)))
    }

    pub fn selected_text(&self) -> Option<&str> {
        self.selection().map(|(a, b)| &self.text[a..b])
    }

    /// Typed or pasted text replaces the selection. Line breaks become
    /// spaces (one line), control characters are dropped, and the field
    /// stops at [`MAX_CHARS`].
    pub fn insert(&mut self, s: &str) {
        self.delete_selection();
        let room = MAX_CHARS.saturating_sub(self.text.chars().count());
        let clean: String = s
            .chars()
            .map(|c| if c == '\n' || c == '\r' || c == '\t' { ' ' } else { c })
            .filter(|c| !c.is_control())
            .take(room)
            .collect();
        self.text.insert_str(self.caret, &clean);
        self.caret += clean.len();
    }

    pub fn backspace(&mut self, word: bool) {
        if self.delete_selection() {
            return;
        }
        let start = if word {
            self.word_left(self.caret)
        } else {
            self.prev(self.caret)
        };
        self.text.replace_range(start..self.caret, "");
        self.caret = start;
    }

    pub fn delete(&mut self, word: bool) {
        if self.delete_selection() {
            return;
        }
        let end = if word {
            self.word_right(self.caret)
        } else {
            self.next(self.caret)
        };
        self.text.replace_range(self.caret..end, "");
    }

    /// Arrow keys: by character, or by word with Ctrl; Shift extends the selection.
    pub fn left(&mut self, word: bool, extend: bool) {
        let to = match (self.selection(), extend) {
            (Some((a, _)), false) => a,
            _ if word => self.word_left(self.caret),
            _ => self.prev(self.caret),
        };
        self.move_to(to, extend);
    }

    pub fn right(&mut self, word: bool, extend: bool) {
        let to = match (self.selection(), extend) {
            (Some((_, b)), false) => b,
            _ if word => self.word_right(self.caret),
            _ => self.next(self.caret),
        };
        self.move_to(to, extend);
    }

    pub fn home(&mut self, extend: bool) {
        self.move_to(0, extend);
    }

    pub fn end(&mut self, extend: bool) {
        self.move_to(self.text.len(), extend);
    }

    pub fn select_all(&mut self) {
        self.anchor = Some(0);
        self.caret = self.text.len();
    }

    /// A click or drag at `at` (a byte offset from the layout's hit test,
    /// snapped back to a char boundary).
    pub fn click(&mut self, at: usize, extend: bool) {
        let mut at = at.min(self.text.len());
        while !self.text.is_char_boundary(at) {
            at -= 1;
        }
        self.move_to(at, extend);
    }

    /// The whole text, for sending; the field is empty afterwards.
    pub fn take(&mut self) -> String {
        self.caret = 0;
        self.anchor = None;
        std::mem::take(&mut self.text)
    }

    pub fn set(&mut self, s: &str) {
        self.text.clear();
        self.caret = 0;
        self.anchor = None;
        self.insert(s);
    }

    /// UTF-16 index of a byte offset, for DirectWrite hit tests.
    pub fn utf16_at(&self, byte: usize) -> usize {
        self.text[..byte.min(self.text.len())].encode_utf16().count()
    }

    /// Byte offset of a UTF-16 index (DirectWrite hit tests), on a char boundary.
    pub fn byte_at_utf16(&self, units: usize) -> usize {
        let mut n = 0;
        for (i, c) in self.text.char_indices() {
            if n >= units {
                return i;
            }
            n += c.len_utf16();
        }
        self.text.len()
    }

    fn move_to(&mut self, to: usize, extend: bool) {
        if extend {
            self.anchor.get_or_insert(self.caret);
        } else {
            self.anchor = None;
        }
        self.caret = to;
    }

    fn delete_selection(&mut self) -> bool {
        match self.selection() {
            Some((a, b)) => {
                self.text.replace_range(a..b, "");
                self.caret = a;
                self.anchor = None;
                true
            }
            None => {
                self.anchor = None;
                false
            }
        }
    }

    fn prev(&self, i: usize) -> usize {
        self.text[..i].char_indices().next_back().map_or(0, |(j, _)| j)
    }

    fn next(&self, i: usize) -> usize {
        self.text[i..].chars().next().map_or(i, |c| i + c.len_utf8())
    }

    /// Start of the word before `i`: skip spaces, then the word.
    fn word_left(&self, i: usize) -> usize {
        let mut j = i;
        let mut seen_word = false;
        for (k, c) in self.text[..i].char_indices().rev() {
            if c.is_whitespace() {
                if seen_word {
                    break;
                }
            } else {
                seen_word = true;
            }
            j = k;
        }
        j
    }

    /// End of the word after `i`: the word, then the spaces after it.
    fn word_right(&self, i: usize) -> usize {
        let mut seen_space = false;
        for (k, c) in self.text[i..].char_indices() {
            if c.is_whitespace() {
                seen_space = true;
            } else if seen_space {
                return i + k;
            }
        }
        self.text.len()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn typing_moving_and_deleting_stay_on_char_boundaries() {
        let mut f = Field::default();
        f.insert("héllo wörld");
        assert_eq!(f.caret(), f.text().len());
        f.left(false, false);
        f.backspace(false);
        assert_eq!(f.text(), "héllo wörd");
        f.home(false);
        f.right(false, false);
        f.right(false, false);
        f.delete(false);
        assert_eq!(f.text(), "hélo wörd");
        f.end(false);
        f.backspace(true);
        assert_eq!(f.text(), "hélo ");
        f.backspace(true);
        assert_eq!(f.text(), "");
        f.backspace(false);
        f.delete(false);
        assert!(f.is_empty());
    }

    #[test]
    fn words_selection_and_replacing() {
        let mut f = Field::default();
        f.insert("open the  menu");
        f.left(true, false);
        assert_eq!(&f.text()[f.caret()..], "menu");
        f.left(true, true);
        assert_eq!(f.selected_text(), Some("the  "));
        f.insert("a ");
        assert_eq!(f.text(), "open a menu");
        f.home(false);
        f.right(true, false);
        assert_eq!(&f.text()[f.caret()..], "a menu");
        f.select_all();
        assert_eq!(f.selected_text(), Some("open a menu"));
        f.right(false, false);
        assert_eq!((f.caret(), f.selection()), (f.text().len(), None));
        f.select_all();
        f.left(false, false);
        assert_eq!(f.caret(), 0, "left on a selection goes to its start");
    }

    #[test]
    fn pasted_text_is_one_clean_line_within_the_limit() {
        let mut f = Field::default();
        f.insert("line one\r\nline\ttwo\u{7}");
        assert_eq!(f.text(), "line one  line two");
        f.set(&"x".repeat(MAX_CHARS + 10));
        assert_eq!(f.text().chars().count(), MAX_CHARS);
        f.insert("more");
        assert_eq!(f.text().chars().count(), MAX_CHARS);
        assert_eq!(f.take().len(), MAX_CHARS);
        assert!(f.is_empty() && f.caret() == 0);
    }

    #[test]
    fn clicks_and_utf16_indices_map_back_to_chars() {
        let mut f = Field::default();
        f.insert("a😀b");
        assert_eq!(f.utf16_at(f.text().len()), 4);
        assert_eq!(f.byte_at_utf16(1), 1);
        assert_eq!(f.byte_at_utf16(3), 5);
        assert_eq!(f.byte_at_utf16(9), f.text().len());
        f.click(3, false); // inside the emoji
        assert_eq!(f.caret(), 1);
        f.click(99, true);
        assert_eq!(f.selected_text(), Some("😀b"));
    }
}
