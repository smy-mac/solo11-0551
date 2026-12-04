CREATE TABLE scenes (
    scene TEXT PRIMARY KEY, seed TEXT NOT NULL, version INTEGER NOT NULL,
    next_tick INTEGER NOT NULL
);
CREATE TABLE segments (
    scene TEXT REFERENCES scenes NOT NULL, segment INTEGER NOT NULL, V INTEGER NOT NULL,
    PRIMARY KEY (scene, segment), CHECK (segment BETWEEN 1 AND 3), CHECK (V BETWEEN 0 AND 6)
);
CREATE TABLE crown_pockets (
    scene TEXT PRIMARY KEY REFERENCES scenes NOT NULL, G INTEGER NOT NULL CHECK (G BETWEEN 0 AND 6)
);
CREATE TABLE line_state (
    scene TEXT PRIMARY KEY REFERENCES scenes NOT NULL, Q INTEGER NOT NULL, phase TEXT NOT NULL
);
CREATE TABLE valves (
    scene TEXT REFERENCES scenes NOT NULL, type TEXT NOT NULL, open INTEGER NOT NULL,
    pending INTEGER NOT NULL, PRIMARY KEY (scene, type)
);
CREATE TABLE surge_tanks (
    scene TEXT PRIMARY KEY REFERENCES scenes NOT NULL, T INTEGER NOT NULL,
    numerator INTEGER NOT NULL, denominator INTEGER NOT NULL CHECK (denominator > 0)
);
CREATE TABLE channels (
    scene TEXT PRIMARY KEY REFERENCES scenes NOT NULL, Y INTEGER NOT NULL
);
CREATE TABLE events (
    scene TEXT REFERENCES scenes NOT NULL, tick INTEGER NOT NULL,
    event TEXT NOT NULL, operation TEXT NOT NULL, request TEXT NOT NULL,
    PRIMARY KEY (scene, tick), UNIQUE (scene, event)
);
CREATE TABLE receipts (
    scene TEXT NOT NULL, tick INTEGER NOT NULL, result TEXT NOT NULL,
    PRIMARY KEY (scene,tick), FOREIGN KEY (scene,tick) REFERENCES events
);
CREATE TABLE line_steps (
    scene TEXT NOT NULL, tick INTEGER NOT NULL, detail TEXT NOT NULL,
    PRIMARY KEY (scene,tick), FOREIGN KEY (scene,tick) REFERENCES events
);
CREATE TABLE gas_legs (
    scene TEXT NOT NULL, tick INTEGER NOT NULL, detail TEXT NOT NULL,
    PRIMARY KEY (scene,tick), FOREIGN KEY (scene,tick) REFERENCES events
);
CREATE TABLE water_legs (
    scene TEXT NOT NULL, tick INTEGER NOT NULL, detail TEXT NOT NULL,
    PRIMARY KEY (scene,tick), FOREIGN KEY (scene,tick) REFERENCES events
);
CREATE TABLE balances (
    scene TEXT NOT NULL, tick INTEGER NOT NULL, detail TEXT NOT NULL,
    PRIMARY KEY (scene,tick), FOREIGN KEY (scene,tick) REFERENCES events
);
