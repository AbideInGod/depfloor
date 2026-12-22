-module(example).
-export([init/2]).

%% cowboy_req:filter_cookies/2 came in cowboy 2.7.0, but rebar.config allows 2.0.0.
init(Req0, State) ->
    Req1 = cowboy_req:filter_cookies([<<"session">>], Req0),
    Req = cowboy_req:reply(200, #{}, <<"Hello">>, Req1),
    {ok, Req, State}.
