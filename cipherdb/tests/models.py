"""A table with one column of each kind, for the connector tests only.

Its app isn't installed, so the table never reaches a real database.
"""

import uuid

from django.db import models


class Thing(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    text = models.TextField()
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    day = models.DateField()
    at_time = models.TimeField()
    moment = models.DateTimeField()
    data = models.JSONField()
    flag = models.BooleanField()

    class Meta:
        app_label = "cipherdb_tests"
