"""Shared pytest fixtures. Tests run against an in-memory SQLite DB, not the real
mealplanner.db, so they never touch scraped data and are safe to run repeatedly."""

import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mealplanner.models import Base, Ingredient, Product, Recipe, RecipeIngredient, Supermarket


@pytest.fixture
def engine():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return engine


@pytest.fixture
def session(engine):
    with Session(engine) as session:
        yield session


@pytest.fixture
def make_recipe(session):
    """Factory fixture: make_recipe(title="...", calories=650, ...) -> Recipe, already
    added and flushed so it has an id, with sensible defaults for every NOT NULL field."""
    counter = {"n": 0}

    def _make(
        title="Test recipe",
        calories=650.0,
        serves=4,
        courses="dinner|main-course",
        ingredients=None,
        **kwargs,
    ):
        counter["n"] += 1
        recipe = Recipe(
            title=title,
            url=f"https://example.com/recipes/{counter['n']}",
            calories=calories,
            serves=serves,
            courses=courses,
            **kwargs,
        )
        session.add(recipe)
        session.flush()

        for name, quantity, unit in (ingredients or []):
            ingredient = session.query(Ingredient).filter_by(name=name).one_or_none()
            if ingredient is None:
                ingredient = Ingredient(name=name)
                session.add(ingredient)
                session.flush()
            recipe.ingredients.append(
                RecipeIngredient(ingredient=ingredient, raw_text=name, quantity=quantity, unit=unit)
            )
        session.flush()
        return recipe

    return _make


@pytest.fixture
def make_product(session):
    counter = {"n": 0}

    def _make(supermarket, name="Test Product", price=1.99, size=None, external_id=None, category=None):
        counter["n"] += 1
        product = Product(
            supermarket_id=supermarket.id,
            external_id=external_id or str(counter["n"]),
            name=name,
            url=f"https://example.com/products/{counter['n']}",
            size=size,
            category=category,
        )
        session.add(product)
        session.flush()
        if price is not None:
            from mealplanner.models import PriceObservation
            product.price_observations.append(PriceObservation(price=price))
        session.flush()
        return product

    return _make


@pytest.fixture
def supermarket(session):
    sm = Supermarket(slug="testmart", name="TestMart")
    session.add(sm)
    session.flush()
    return sm
