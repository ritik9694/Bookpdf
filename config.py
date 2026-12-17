#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# (c) ACE 

import os

class Config(object):
    # get a token from @BotFather
    BOT_TOKEN = os.environ.get("BOT_TOKEN", "9058601272:AAHALZUuHIS8B5K7Bi_N3pk2H7u4uxaELUo")
    API_ID = int(os.environ.get("API_ID", "39185346"))
    API_HASH = os.environ.get("API_HASH", "83c56bcdf8a489762436302292302372")
    AUTH_USERS = os.environ.get("AUTH_USERS", "7725101495")
