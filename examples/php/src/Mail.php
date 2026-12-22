<?php

namespace Example;

use Monolog\Handler\SymfonyMailerHandler;

final class Mail
{
    public static function handler($mailer, $email): SymfonyMailerHandler
    {
        return new SymfonyMailerHandler($mailer, $email);
    }
}
