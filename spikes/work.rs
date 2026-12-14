use std::{collections::VecDeque,time::Instant,io::{Write,stdout}};
const ROWS:usize=2048;
fn line(n:usize)->String {format!("{n:06}  [INFO]  Проверка вывода  /demo/worker  |  frame {:05}  |  UTF-8  |  ok",n/1000)}
pub struct Bench{tabs:Vec<VecDeque<String>>,counter:usize,start:Option<Instant>,keys:usize,ack:bool,ready:bool}
impl Bench {
 pub fn new()->Self{let count=std::env::args().nth(1).and_then(|v|v.parse::<usize>().ok()).unwrap_or(1).clamp(1,10);Self{tabs:(0..count).map(|_|(0..ROWS).map(line).collect()).collect(),counter:0,start:None,keys:0,ack:false,ready:false}}
 pub fn busy(&self)->bool{self.start.is_some()&&self.counter<200000}
 pub fn key(&mut self){self.keys+=1;self.ack=true;self.start.get_or_insert_with(Instant::now);}
 pub fn frame(&mut self)->String{
 let count=self.tabs.len();let busy=self.busy();let tab=&mut self.tabs[0];
 if busy{for _ in 0..1000{self.counter+=1;tab.pop_front();tab.push_back(line(self.counter));}}
 let mut view=format!("Vulporyn    |    Tabs: {count:02}    |    Rows: {:06} / 200000    |    Input: {:04}\n",self.counter,self.keys);
 for l in tab.iter().skip(ROWS-24){view.push_str(l);view.push('\n');}
 view.push_str("demo@vulporyn:~$  Press space to start / send input");
 if !self.ready{println!("READY");self.ready=true;}
 if self.ack{println!("KEY {}",self.keys);self.ack=false;}
 if busy&&self.counter==200000{println!("DONE {}",self.start.unwrap().elapsed().as_micros());}
 let _=stdout().flush();view
 }
}
