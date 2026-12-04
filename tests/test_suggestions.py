"""Alias suggestions for subject names, and for attribute names other subjects use."""

import pytest

from memorymesh.normalize import similar_subjects


@pytest.mark.parametrize("new, known", [
    ("srv-a", "server-a"),            # abbreviation by consonants
    ("prod-db", "production-database"),  # abbreviation by prefix, and a known one
    ("server-01", "server-1"),        # the same number written differently
    ("shopdb", "shop-db"),            # the same name without a separator
    ("lb", "load-balancer"),          # initials
    ("db-prod", "prod-db"),           # the same words in another order
    ("billing-servce", "billing-service"),  # a typo in a longer word
    ("k8s-cluster", "kubernetes-cluster"),
])
def test_subject_names_that_may_mean_the_same(new, known):
    assert similar_subjects(new, [known, "laptop"]) == [known]


@pytest.mark.parametrize("new, known", [
    ("api", "app"),               # one letter apart, but short words are different words
    ("shop-db", "shop"),          # a word the other lacks names something else
    ("api-gateway", "api"),
    ("server-a", "server-b"),     # single letters and numbers must be equal
    ("server-1", "server-2"),
    ("cat", "cart"),
    ("api", "application"),       # not the start of the word, and not its consonants
    ("db", "dashboard"),
    ("mysql", "mssql"),
    ("staging", "prod"),
])
def test_subject_names_alike_but_different_are_not_suggested(new, known):
    assert similar_subjects(new, [known]) == []
