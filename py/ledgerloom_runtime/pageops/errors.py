#!/usr/bin/env python3
# -*- coding: utf-8 -*-
class PageOpsError(RuntimeError):
    pass


class PageNotReady(PageOpsError):
    pass


class PageStructureChanged(PageOpsError):
    pass
