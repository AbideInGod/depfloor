using Discord;

namespace Example;

public static class Errors
{
    public static bool IsWidgetDisabled(DiscordErrorCode code) =>
        code == DiscordErrorCode.GuildWigitDisabled;
}
