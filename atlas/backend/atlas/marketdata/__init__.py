"""Market Data Engine (Phase 2): provider-independent ingestion, normalization,
validation, candle construction, continuous series and feed-quality monitoring.

Data flow:  provider adapter -> ProviderEvent -> Normalizer -> StreamValidator
            -> (raw + normalized persistence) -> CandleBuilder -> bars
            -> FeedMonitor (freshness, latency, quality) -> API / WebSocket.
Nothing here ever fabricates missing data: gaps are detected and reported.
"""
