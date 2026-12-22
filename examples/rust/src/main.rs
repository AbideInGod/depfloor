use memchr::memmem;

fn main() {
    println!("{:?}", memmem::find(b"a needle", b"needle"));
}
