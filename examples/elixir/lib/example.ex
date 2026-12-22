defmodule Example do
  # Timex.TimezoneInfo.format_offset/1 came in timex 3.7.8, but mix.exs allows 3.6.0.
  def offset(zone) do
    zone |> Timex.Timezone.get() |> Timex.TimezoneInfo.format_offset()
  end
end
