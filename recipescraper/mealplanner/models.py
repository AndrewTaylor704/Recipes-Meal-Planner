from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


@event.listens_for(Engine, "connect")
def _enable_sqlite_foreign_keys(dbapi_connection, connection_record):
    # SQLite parses and stores FOREIGN KEY declarations but does not enforce them
    # unless this pragma is set on every connection - without it, ON DELETE CASCADE
    # below is silently a no-op, and a raw bulk `Query.delete()` (which bypasses
    # SQLAlchemy's own ORM-level cascade/delete-orphan handling entirely) can leave
    # child rows (e.g. IngredientProductMatch, PriceObservation) pointing at a Product
    # that no longer exists. Found in the wild: a bulk delete of stale Aldi products
    # left ~19,000 orphaned ingredient_product_match rows and ~9,000 orphaned
    # price_observation rows behind. Harmless no-op on non-sqlite DBAPI connections.
    if type(dbapi_connection).__module__.startswith("sqlite3"):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


LOW_SALT_MAX_G_PER_SERVING = 2.0
# A third of the lower (women's) NHS daily saturated fat limit of 20g - mirrors the
# low_salt reasoning: a single meal at a third of the daily allowance leaves reasonable
# room for the rest of the day's food, without misapplying a per-100g packaged-food
# labelling threshold to a whole cooked portion.
LOW_SATURATED_FAT_MAX_G_PER_SERVING = 6.5


class Supermarket(Base):
    __tablename__ = "supermarket"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(50), unique=True)
    name: Mapped[str] = mapped_column(String(100))

    products: Mapped[list["Product"]] = relationship(back_populates="supermarket")


class Product(Base):
    __tablename__ = "product"
    __table_args__ = (UniqueConstraint("supermarket_id", "external_id", name="uq_product_supermarket_external_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    supermarket_id: Mapped[int] = mapped_column(ForeignKey("supermarket.id", ondelete="CASCADE"))
    external_id: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(255))
    url: Mapped[str] = mapped_column(String(500))
    size: Mapped[str | None] = mapped_column(String(100), nullable=True)
    category: Mapped[str | None] = mapped_column(String(100), nullable=True)
    first_seen: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    supermarket: Mapped["Supermarket"] = relationship(back_populates="products")
    price_observations: Mapped[list["PriceObservation"]] = relationship(
        back_populates="product", cascade="all, delete-orphan"
    )
    ingredient_matches: Mapped[list["IngredientProductMatch"]] = relationship(
        back_populates="product", cascade="all, delete-orphan"
    )

    @property
    def latest_price(self) -> float | None:
        if not self.price_observations:
            return None
        # Tie-broken by id (autoincrement, so always true insertion order), not just
        # observed_at - two observations recorded within the same clock tick (e.g. a
        # fast reload inserting several price changes back-to-back) would otherwise tie
        # on timestamp alone and max() could arbitrarily return the older one.
        return max(self.price_observations, key=lambda p: (p.observed_at, p.id)).price

    @property
    def historical_average_price(self) -> float | None:
        """Average price across all observations *before* the latest one - i.e. what this
        product has typically cost, for comparison against what it costs right now. Only
        meaningful once a few monthly refreshes have accumulated more than one observation."""
        if len(self.price_observations) < 2:
            return None
        ordered = sorted(self.price_observations, key=lambda p: (p.observed_at, p.id))
        earlier = ordered[:-1]
        return sum(p.price for p in earlier) / len(earlier)

    @property
    def is_good_deal(self) -> bool:
        """True if the current price is at least 10% below its historical average."""
        latest, average = self.latest_price, self.historical_average_price
        if latest is None or average is None:
            return False
        return latest <= average * 0.9


class PriceObservation(Base):
    __tablename__ = "price_observation"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("product.id", ondelete="CASCADE"), index=True)
    price: Mapped[float] = mapped_column(Float)
    observed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    product: Mapped["Product"] = relationship(back_populates="price_observations")


class Recipe(Base):
    __tablename__ = "recipe"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(50), default="bbcgoodfood")
    title: Mapped[str] = mapped_column(String(255))
    url: Mapped[str] = mapped_column(String(500), unique=True)
    difficulty: Mapped[str | None] = mapped_column(String(50), nullable=True)
    calories: Mapped[float | None] = mapped_column(Float, nullable=True)
    protein_g: Mapped[float | None] = mapped_column(Float, nullable=True)
    fat_g: Mapped[float | None] = mapped_column(Float, nullable=True)
    carbs_g: Mapped[float | None] = mapped_column(Float, nullable=True)
    salt_g: Mapped[float | None] = mapped_column(Float, nullable=True)
    saturates_g: Mapped[float | None] = mapped_column(Float, nullable=True)
    serves: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rating: Mapped[float | None] = mapped_column(Float, nullable=True)
    prep_time_mins: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cook_time_mins: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_time_mins: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # True if prep_time_mins/cook_time_mins (or part of them) came from scanning the
    # method text rather than the source's own structured data - see time_inference.py.
    times_inferred: Mapped[bool] = mapped_column(Boolean, default=False)
    # True if any of calories/protein_g/fat_g/carbs_g/salt_g/saturates_g were filled in
    # from similar recipes' known values rather than the source's own data - some sites
    # (archanaskitchen, koreanbapsang, vickypham, ...) never publish nutrition facts at
    # all, which would otherwise make every one of their recipes invisible to the
    # planner (calories is a hard filter requirement). See calorie_estimator.py.
    nutrition_estimated: Mapped[bool] = mapped_column(Boolean, default=False)
    method: Mapped[str | None] = mapped_column(Text, nullable=True)
    courses: Mapped[str | None] = mapped_column(String(255), nullable=True)  # pipe-separated
    keywords: Mapped[str | None] = mapped_column(Text, nullable=True)  # pipe-separated
    is_favorite: Mapped[bool] = mapped_column(Boolean, default=False)
    is_disliked: Mapped[bool] = mapped_column(Boolean, default=False)
    # The user's own 1-5 star rating - distinct from `rating` above (the source site's
    # public rating, e.g. BBC Good Food's "4.8 out of 5"). None means not yet rated.
    user_rating: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cuisine: Mapped[str | None] = mapped_column(String(50), nullable=True)
    # Fast-access cache of the most recent planning, kept alongside the full log in
    # MealHistory below - avoids a join/aggregate query on every _passes_filters() check
    # (called once per candidate recipe on every plan generation).
    last_planned_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    vegetarian: Mapped[bool] = mapped_column(Boolean, default=False)
    vegan: Mapped[bool] = mapped_column(Boolean, default=False)
    healthy: Mapped[bool] = mapped_column(Boolean, default=False)
    high_protein: Mapped[bool] = mapped_column(Boolean, default=False)
    low_calorie: Mapped[bool] = mapped_column(Boolean, default=False)
    low_fat: Mapped[bool] = mapped_column(Boolean, default=False)
    freezable: Mapped[bool] = mapped_column(Boolean, default=False)
    low_sugar: Mapped[bool] = mapped_column(Boolean, default=False)
    gluten_free: Mapped[bool] = mapped_column(Boolean, default=False)
    easily_doubled: Mapped[bool] = mapped_column(Boolean, default=False)
    easily_halved: Mapped[bool] = mapped_column(Boolean, default=False)
    high_fibre: Mapped[bool] = mapped_column(Boolean, default=False)
    dairy_free: Mapped[bool] = mapped_column(Boolean, default=False)
    egg_free: Mapped[bool] = mapped_column(Boolean, default=False)
    keto: Mapped[bool] = mapped_column(Boolean, default=False)
    low_carb: Mapped[bool] = mapped_column(Boolean, default=False)
    nut_free: Mapped[bool] = mapped_column(Boolean, default=False)

    ingredients: Mapped[list["RecipeIngredient"]] = relationship(
        back_populates="recipe", cascade="all, delete-orphan"
    )
    history: Mapped[list["MealHistory"]] = relationship(
        back_populates="recipe", cascade="all, delete-orphan", order_by="MealHistory.planned_at.desc()"
    )

    @property
    def low_salt(self) -> bool:
        """Salt per serving at or under a third of the NHS's <6g/day adult guideline -
        not the stricter UK FSA per-100g "green" traffic-light threshold (0.3g/100g),
        which is meant for labelling packaged ingredients and would exclude nearly every
        home-cooked, seasoned dinner recipe if applied to a whole portion. Unknown salt
        data (salt_g is None, e.g. a recipe scraped before this field existed) is treated
        as "not low salt" rather than a free pass, same as the other data-quality gates
        in _passes_filters."""
        return self.salt_g is not None and self.salt_g <= LOW_SALT_MAX_G_PER_SERVING

    @property
    def low_saturated_fat(self) -> bool:
        """See low_salt - same reasoning, applied to saturated fat instead of salt.
        Unknown data is treated as "not low saturated fat", not a free pass."""
        return self.saturates_g is not None and self.saturates_g <= LOW_SATURATED_FAT_MAX_G_PER_SERVING


class MealHistory(Base):
    """One row per time a recipe was actually planned/cooked (see
    mealplanner.planner.mark_plan_cooked) - unlike Recipe.last_planned_at (a single
    mutable timestamp, kept as a fast-access cache), this is an append-only log so the
    UI can show real history ("cooked 5 times, most recently 3 weeks ago") rather than
    just the latest occurrence."""

    __tablename__ = "meal_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    recipe_id: Mapped[int] = mapped_column(ForeignKey("recipe.id", ondelete="CASCADE"), index=True)
    meal_type: Mapped[str] = mapped_column(String(10))  # "dinner" or "lunch"
    family_size: Mapped[int] = mapped_column(Integer)
    planned_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    recipe: Mapped["Recipe"] = relationship(back_populates="history")


class Ingredient(Base):
    """A canonical ingredient name, e.g. 'rapeseed oil', shared across recipes."""

    __tablename__ = "ingredient"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), unique=True)
    # A staple (oil, salt, dried spices, etc.) reused across many recipes and typically
    # already on hand, vs. bought fresh for one particular meal - see store_cupboard.py.
    is_store_cupboard: Mapped[bool] = mapped_column(Boolean, default=False)

    recipe_uses: Mapped[list["RecipeIngredient"]] = relationship(back_populates="ingredient")
    product_matches: Mapped[list["IngredientProductMatch"]] = relationship(
        back_populates="ingredient", cascade="all, delete-orphan"
    )


class RecipeIngredient(Base):
    """One ingredient line as it appears in one recipe (raw text + parsed quantity/unit)."""

    __tablename__ = "recipe_ingredient"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # index=True on both - SQLite doesn't index foreign keys automatically, and without
    # this, filtering recipe_ingredient by either column (e.g. clearing/rebuilding one
    # recipe's ingredient lines, or looking up an ingredient's uses) is a full table scan
    # - confirmed via EXPLAIN QUERY PLAN and measured taking the bulk of an ETL reload.
    recipe_id: Mapped[int] = mapped_column(ForeignKey("recipe.id", ondelete="CASCADE"), index=True)
    ingredient_id: Mapped[int] = mapped_column(ForeignKey("ingredient.id", ondelete="CASCADE"), index=True)
    raw_text: Mapped[str] = mapped_column(String(500))
    quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    unit: Mapped[str | None] = mapped_column(String(50), nullable=True)

    recipe: Mapped["Recipe"] = relationship(back_populates="ingredients")
    ingredient: Mapped["Ingredient"] = relationship(back_populates="recipe_uses")


class IngredientProductMatch(Base):
    """A candidate link between a canonical ingredient and a supermarket product, found by fuzzy matching."""

    __tablename__ = "ingredient_product_match"
    __table_args__ = (UniqueConstraint("ingredient_id", "product_id", name="uq_ingredient_product"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # ingredient_id already gets an index "for free" as the leading column of the
    # (ingredient_id, product_id) unique constraint above - only product_id needs one
    # explicitly, for the planner's per-supermarket matchable-ingredient lookups.
    ingredient_id: Mapped[int] = mapped_column(ForeignKey("ingredient.id", ondelete="CASCADE"))
    product_id: Mapped[int] = mapped_column(ForeignKey("product.id", ondelete="CASCADE"), index=True)
    confidence: Mapped[float] = mapped_column(Float)

    ingredient: Mapped["Ingredient"] = relationship(back_populates="product_matches")
    product: Mapped["Product"] = relationship(back_populates="ingredient_matches")


class IngredientProductCorrection(Base):
    """A user's manual correction to a specific (ingredient, product) pairing that
    build_ingredient_product_matches got wrong - flagged from the shopping list in the
    Streamlit app. Two things happen when one is recorded (see mealplanner.corrections):
    the bad (ingredient_id, product_id) match is deleted immediately, and if the user
    gave a suggested_ingredient, a new (suggested_ingredient_id, product_id) match is
    created immediately, both confidence=100 (human-verified, not a fuzzy-matching
    guess). Consulted by every future build_ingredient_product_matches run too, via
    rejected_pairs/suggested_pairs, so a correction survives a full match rebuild
    instead of just being a one-off fix that a subsequent re-scrape would undo."""

    __tablename__ = "ingredient_product_correction"
    __table_args__ = (UniqueConstraint("ingredient_id", "product_id", name="uq_correction_ingredient_product"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # The (ingredient, product) pairing being flagged as wrong.
    ingredient_id: Mapped[int] = mapped_column(ForeignKey("ingredient.id", ondelete="CASCADE"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("product.id", ondelete="CASCADE"), index=True)
    # What the product should actually match to instead, if the user gave one - None
    # means "just wrong, no suggested replacement" (still useful: keeps the bad match
    # from ever being re-added by a future rebuild).
    suggested_ingredient_id: Mapped[int | None] = mapped_column(
        ForeignKey("ingredient.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    ingredient: Mapped["Ingredient"] = relationship(foreign_keys=[ingredient_id])
    product: Mapped["Product"] = relationship()
    suggested_ingredient: Mapped["Ingredient | None"] = relationship(foreign_keys=[suggested_ingredient_id])


class IngredientProductAuditFlag(Base):
    """Historical/legacy: rows here represent a (ingredient, product) match the
    automated LLM triage (see mealplanner.llm_audit.triage_stratified_sample) once
    couldn't confidently resolve on its own - the fast primary model (qwen2.5:14b) said
    the match was wrong, but the slower confirm model (qwen2.5:32b) disagreed. Per
    explicit user instruction, after manually reviewing a number of these the confirm
    model's reversal was found almost always right, so triage_stratified_sample no
    longer creates new rows here - a split verdict is now trusted and the match kept
    outright (except the one known flavoured-yogurt exception, auto-corrected instead,
    see _is_flavoured_yogurt_mismatch). This table/model and the Streamlit review queue
    UI are kept only so any pre-existing rows remain visible/resolvable; see
    mealplanner.llm_audit.resolve_outstanding_flags for the one-off cleanup that
    applies the new policy to whatever was still outstanding when it changed.

    A double-NO (both models agree it's wrong) doesn't get a row here at all - that's
    auto-corrected immediately via mealplanner.corrections.record_correction instead."""

    __tablename__ = "ingredient_product_audit_flag"
    __table_args__ = (UniqueConstraint("ingredient_id", "product_id", name="uq_audit_flag_ingredient_product"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ingredient_id: Mapped[int] = mapped_column(ForeignKey("ingredient.id", ondelete="CASCADE"), index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("product.id", ondelete="CASCADE"), index=True)
    reason_primary: Mapped[str] = mapped_column(String(500))
    reason_secondary: Mapped[str] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    ingredient: Mapped["Ingredient"] = relationship()
    product: Mapped["Product"] = relationship()
