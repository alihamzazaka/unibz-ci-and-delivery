"""Load test of the Equipment Lending system, through the gateway (like the web page).

One simulated user repeats a fixed mix of the web page's actions, with 0.5-1.5 s of
"think time" between them (about one request per second per user):

    weight  request                                  answered by
    4       GET  /api/equipment                      equipment-service
    2       GET  /api/equipment/search?from=&to=     equipment-service
    3       GET  /api/loans                          loan-service
    1       POST /api/loans  +  POST .../cancel      loan-service -> equipment-service (direct call),
                                                     then loan events -> RabbitMQ -> equipment-service

The borrow-and-cancel pair keeps the number of active loans small and constant, so every user
count starts from, and keeps, the same amount of data. A 409 (the item is already lent on those
days) is the no-overlap business rule answering correctly, so it counts as a success.
A request fails if it gets any other error status, a connection error, or no answer within 10 s.

Run (perf/run_load_test.py does this for every user count, in a container on the Compose network):
    locust -f perf/locustfile.py --headless -H http://localhost:8010 -u 100 -r 10 -t 2m
"""
import random
from datetime import date, timedelta

from locust import FastHttpUser, between, task

FIRST_DAY = date(2030, 1, 1)


class WebUser(FastHttpUser):
    wait_time = between(0.5, 1.5)
    network_timeout = 10.0          # a user gives up after 10 s: counted as a failure
    connection_timeout = 10.0

    def on_start(self):
        self.equipment_ids: list[int] = []
        self.load_items()

    def load_items(self):
        """The items this user can borrow (asked again later if the equipment-service is down now)."""
        with self.client.get("/api/equipment", name="GET /api/equipment", catch_response=True) as r:
            if r.status_code == 200:
                self.equipment_ids = [item["id"] for item in r.json()]

    @task(4)
    def list_equipment(self):
        self.client.get("/api/equipment", name="GET /api/equipment")

    @task(2)
    def search_equipment(self):
        start = FIRST_DAY + timedelta(days=random.randrange(3650))
        self.client.get(f"/api/equipment/search?from={start}&to={start + timedelta(days=2)}",
                        name="GET /api/equipment/search")

    @task(3)
    def list_loans(self):
        self.client.get("/api/loans", name="GET /api/loans")

    @task(1)
    def borrow_and_cancel(self):
        if not self.equipment_ids:
            self.load_items()
            return
        start = FIRST_DAY + timedelta(days=random.randrange(3650))
        loan = {"equipment_id": random.choice(self.equipment_ids), "borrower": "locust",
                "date_from": str(start), "date_to": str(start + timedelta(days=random.randrange(3)))}
        with self.client.post("/api/loans", json=loan, name="POST /api/loans", catch_response=True) as r:
            if r.status_code == 409:            # business rule: already lent on those days
                r.success()
                return
            if r.status_code != 201:
                return                          # already marked as a failure by Locust
            loan_id = r.json()["id"]
        self.client.post(f"/api/loans/{loan_id}/cancel", name="POST /api/loans/{id}/cancel")
