rockspec_format = "3.0"
package = "example"
version = "0.1-1"
source = { url = "git+https://github.com/AbideInGod/depfloor.git" }
dependencies = {
   "lua >= 5.1",
   "penlight >= 1.3.0",
}
build = { type = "builtin", modules = { example = "src/example.lua" } }
