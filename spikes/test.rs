mod work;
#[test]
fn scrollback_and_stop(){
 let mut b=work::Bench::new();let s=b.frame();assert!(!b.busy());assert!(s.contains("Проверка"));assert_eq!(s.lines().count(),26);b.key();assert!(b.busy());let mut last=String::new();for _ in 0..500 {last=b.frame();if !b.busy(){break}}
 assert!(!b.busy());assert!(last.contains("200000"));b.key();assert!(!b.busy());
}
