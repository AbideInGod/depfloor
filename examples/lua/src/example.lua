local utils = require("pl.utils")
local stringx = require("pl.stringx")

-- utils.kpairs came in a later Penlight, but the rockspec allows 1.3.0.
local function names(settings)
   local found = {}
   for name in utils.kpairs(settings) do
      found[#found + 1] = stringx.strip(name)
   end
   return found
end

return { names = names }
