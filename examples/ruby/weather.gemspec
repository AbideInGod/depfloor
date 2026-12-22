Gem::Specification.new do |spec|
  spec.name = "weather"
  spec.version = "1.0.0"
  spec.summary = "Example"
  spec.authors = ["depfloor"]
  spec.files = Dir["lib/**/*.rb"]
  spec.required_ruby_version = ">= 3.0"

  spec.add_dependency "faraday", "~> 2.0"
end
