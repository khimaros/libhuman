//! the c interface that every other language binds to. see `core/libhuman.h`.

use crate::call::reply;
use crate::model::Model;
use std::ffi::{CStr, CString, c_char};
use std::path::Path;
use std::ptr::null_mut;

const VALUES_PER_POINT: usize = 3;

/// loads a model file, returning null if it cannot be read.
///
/// # Safety
/// `path` must be a valid nul terminated string.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn libhuman_load(path: *const c_char, seed: u64) -> *mut Model {
    if path.is_null() {
        return null_mut();
    }
    let Ok(path) = (unsafe { CStr::from_ptr(path) }).to_str() else {
        return null_mut();
    };
    match Model::load(Path::new(path), seed) {
        Ok(model) => Box::into_raw(Box::new(model)),
        Err(_) => null_mut(),
    }
}

/// loads a model from the text of an exported file, returning null if it is not valid.
///
/// # Safety
/// `text` must be a valid nul terminated string.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn libhuman_load_text(text: *const c_char, seed: u64) -> *mut Model {
    if text.is_null() {
        return null_mut();
    }
    let Ok(text) = (unsafe { CStr::from_ptr(text) }).to_str() else {
        return null_mut();
    };
    match Model::from_text(text, seed) {
        Ok(model) => Box::into_raw(Box::new(model)),
        Err(_) => null_mut(),
    }
}

/// runs one primitive from a json request, and returns json holding `ok` or `error`. this is how
/// bindings reach everything, so a new primitive does not change this interface.
///
/// # Safety
/// `model` must be live and `request` a valid nul terminated string. free the result with
/// `libhuman_string_free`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn libhuman_call(model: *mut Model, request: *const c_char) -> *mut c_char {
    let model = unsafe { &mut *model };
    let text = unsafe { CStr::from_ptr(request) }.to_string_lossy();
    CString::new(reply(model, &text)).map_or(null_mut(), CString::into_raw)
}

/// frees text returned by `libhuman_call`.
///
/// # Safety
/// `text` must be exactly what `libhuman_call` returned.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn libhuman_string_free(text: *mut c_char) {
    if !text.is_null() {
        drop(unsafe { CString::from_raw(text) });
    }
}

/// frees a model. null is ignored.
///
/// # Safety
/// `model` must come from `libhuman_load` and must not be used afterward.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn libhuman_free(model: *mut Model) {
    if !model.is_null() {
        drop(unsafe { Box::from_raw(model) });
    }
}

/// returns (wait_ms, x, y) triples, and writes how many values that is to `length`.
///
/// # Safety
/// `model` must be live, and `length` must point to writable memory. free the result with
/// `libhuman_values_free`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn libhuman_reach(
    model: *mut Model,
    x0: f64,
    y0: f64,
    x1: f64,
    y1: f64,
    width: f64,
    height: f64,
    length: *mut usize,
) -> *mut f64 {
    let model = unsafe { &mut *model };
    let points = model.reach((x0, y0), (x1, y1), (width, height));
    let mut values = Vec::with_capacity(points.len() * VALUES_PER_POINT);
    for point in points {
        values.extend([point.wait_ms, point.x, point.y]);
    }
    let values = values.into_boxed_slice();
    unsafe { *length = values.len() };
    Box::into_raw(values).cast()
}

/// frees values returned by `libhuman_reach`.
///
/// # Safety
/// `values` and `length` must be exactly what `libhuman_reach` returned.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn libhuman_values_free(values: *mut f64, length: usize) {
    if !values.is_null() {
        let slice = std::ptr::slice_from_raw_parts_mut(values, length);
        drop(unsafe { Box::from_raw(slice) });
    }
}
