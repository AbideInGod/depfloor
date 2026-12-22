defmodule Example.MixProject do
  use Mix.Project

  def project do
    [app: :example, version: "0.1.0", elixir: "~> 1.14", deps: deps()]
  end

  defp deps do
    [
      {:timex, "~> 3.6"}
    ]
  end
end
