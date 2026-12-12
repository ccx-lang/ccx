#![no_std]

extern "C" {
    fn benchmark_step(value: u64, index: u64) -> u64;
}

#[no_mangle]
pub unsafe extern "C" fn benchmark_sum(data: *const u64, count: u64) -> u64 {
    let mut sum = 0u64;
    for i in 0..count {
        sum = sum.wrapping_add(unsafe { *data.add(i as usize) });
    }
    sum
}

#[no_mangle]
pub extern "C" fn benchmark_serial(mut value: u64, count: u64) -> u64 {
    for i in 0..count {
        value ^= value >> 13;
        value = value.wrapping_mul(0x9E3779B185EBCA87).wrapping_add(i);
    }
    value
}

#[no_mangle]
pub extern "C" fn benchmark_call(mut value: u64, count: u64) -> u64 {
    for i in 0..count {
        value = unsafe { benchmark_step(value, i) };
    }
    value
}
