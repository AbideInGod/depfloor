require "faraday"

module Weather
  class Busy < StandardError; end

  def self.today(city)
    connection = Faraday.new(url: "https://weather.example") do |builder|
      builder.response :raise_error
    end
    connection.get("today", city: city).body
  rescue Faraday::TooManyRequestsError
    raise Busy, "try again later"
  end
end
