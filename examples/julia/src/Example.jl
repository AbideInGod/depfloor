module Example

# BroadcastedInvertedIndex came in InvertedIndices 1.1.0, but Project.toml allows 1.0.0.
using InvertedIndices: BroadcastedInvertedIndex, Not

is_broadcasted(index) = index isa BroadcastedInvertedIndex

end
