//! Identity of a D3D11 staging texture, pure.
//!
//! A staging texture can be reused while the captured texture keeps the same
//! width, height, format and sample layout; any of those changing needs a new
//! staging texture before `CopyResource`.

/// The source texture layout a staging texture was created for.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct StagingKey {
    pub width: u32,
    pub height: u32,
    pub mip_levels: u32,
    pub array_size: u32,
    pub format: i32,
    pub sample_count: u32,
    pub sample_quality: u32,
}

impl StagingKey {
    /// Whether an existing staging texture created for this key can be reused
    /// for `other`.
    pub fn matches(&self, other: &Self) -> bool {
        self == other
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const BASE: StagingKey = StagingKey {
        width: 1920,
        height: 1080,
        mip_levels: 1,
        array_size: 1,
        format: 87, // DXGI_FORMAT_B8G8R8A8_UNORM
        sample_count: 1,
        sample_quality: 0,
    };

    #[test]
    fn the_same_layout_reuses_the_staging_texture() {
        assert!(BASE.matches(&BASE));
        assert!(BASE.matches(&StagingKey { ..BASE }));
    }

    #[test]
    fn a_resized_or_different_format_needs_a_new_texture() {
        assert!(!BASE.matches(&StagingKey { width: 1280, ..BASE }));
        assert!(!BASE.matches(&StagingKey { height: 720, ..BASE }));
        assert!(!BASE.matches(&StagingKey { format: 28, ..BASE }));
        assert!(!BASE.matches(&StagingKey {
            sample_count: 2,
            ..BASE
        }));
        assert!(!BASE.matches(&StagingKey { array_size: 2, ..BASE }));
        assert!(!BASE.matches(&StagingKey { mip_levels: 2, ..BASE }));
        assert!(!BASE.matches(&StagingKey {
            sample_quality: 1,
            ..BASE
        }));
    }
}
