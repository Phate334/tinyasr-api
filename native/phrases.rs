
// Local extension to the pinned ffi module. The caller owns the file and
// passes a NUL-terminated UTF-8 list for the duration of this call only.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn api_set_phrases(f: *mut CFile, lines: *const c_char, score: f32) {
    if let Some(file) = unsafe { f.as_mut() } {
        let phrases: Vec<_> = unsafe { text(lines) }.lines().collect();
        file.f.set_context_phrases(&phrases, score);
    }
}
