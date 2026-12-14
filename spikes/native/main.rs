#[path="../work.rs"] mod work;
use std::ffi::c_void;
struct State { bench:work::Bench, text:Vec<u16> }
extern "C" { fn run_window(state:*mut c_void, software:bool)->i32; }
#[no_mangle]
unsafe extern "C" fn input(state:*mut State){ (*state).bench.key(); }
#[no_mangle]
unsafe extern "C" fn frame(state:*mut State, next:*mut bool)->*const u16 {
    let s=&mut *state;
    s.text.clear();
    s.text.extend(s.bench.frame().encode_utf16());
    s.text.push(0);
    *next=s.bench.busy();
    s.text.as_ptr()
}
fn main(){
    let mut state=State{bench:work::Bench::new(),text:Vec::new()};
    let code=unsafe{run_window((&mut state as *mut State).cast(),std::env::args().any(|a|a=="--software"))};
    if code!=0{std::process::exit(code)}
}
