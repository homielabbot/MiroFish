"""
Graphiti adapter - drop-in replacement for Zep Cloud
Builds temporal knowledge graphs locally with Neo4j
"""

import os
import time
import threading
import json
from typing import Dict, Any, List, Optional, Callable
from dataclasses import dataclass
from datetime import datetime
from queue import Queue, Empty

try:
    from graphiti_core import Graphiti
    from graphiti_core.nodes import EpisodeType
    GRAPHITI_AVAILABLE = True
except ImportError:
    GRAPHITI_AVAILABLE = False

from ..config import Config
from ..utils.logger import get_logger

logger = get_logger('mirofish.graphiti_memory_updater')


@dataclass
class AgentActivity:
    """Agent activity record - same interface as Zep adapter"""
    platform: str
    agent_id: int
    agent_name: str
    action_type: str
    action_args: Dict[str, Any]
    round_num: int
    timestamp: str
    
    def to_episode_text(self) -> str:
        """Convert activity to natural language for Graphiti"""
        action_desc = {
            "CREATE_POST": "created a post",
            "LIKE_POST": "liked a post",
            "COMMENT_POST": "commented on a post",
            "SEARCH_POSTS": "searched for posts",
            "VIEW_FEED": "viewed their feed",
            "FOLLOW_USER": "followed a user",
            "SEND_MESSAGE": "sent a message",
            "SHARE_CONTENT": "shared content",
            "INVITE_FRIEND": "invited a friend using referral code",
            "OPEN_APP": "opened the Chunkr app",
            "SWIPE_PROFILE": "swiped through profiles",
            "MATCH_USER": "matched with another user",
            "UPGRADE_PREMIUM": "upgraded to premium subscription",
            "WRITE_REVIEW": "wrote an App Store review",
        }.get(self.action_type, f"performed action: {self.action_type}")
        
        # Build rich description
        desc_parts = [f"{self.agent_name} {action_desc}"]
        
        # Add context from action_args
        if self.action_args.get("content"):
            desc_parts.append(f'"{self.action_args["content"][:200]}..."')
        if self.action_args.get("target_user"):
            desc_parts.append(f"targeting {self.action_args['target_user']}")
        if self.action_args.get("platform"):
            desc_parts.append(f"on {self.action_args['platform']}")
        
        return " ".join(desc_parts)


class GraphitiMemoryUpdater:
    """
    Graphiti-based graph memory updater
    Drop-in replacement for ZepGraphMemoryUpdater
    """
    
    BATCH_SIZE = 10
    BATCH_TIMEOUT = 5.0
    
    def __init__(self, graph_id: str, api_key: Optional[str] = None):
        """
        Initialize Graphiti memory updater
        
        Args:
            graph_id: Unique identifier for this simulation/graph
            api_key: Ignored (Graphiti uses local Neo4j, not API keys)
        """
        self.graph_id = graph_id
        self.api_key = api_key
        self.graphiti: Optional[Graphiti] = None
        self._queue: Queue = Queue()
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._batch: List[AgentActivity] = []
        self._last_batch_time = time.time()
        
        # Neo4j connection - local instance
        self.neo4j_uri = os.environ.get('NEO4J_URI', 'bolt://localhost:7687')
        self.neo4j_user = os.environ.get('NEO4J_USER', 'neo4j')
        self.neo4j_password = os.environ.get('NEO4J_PASSWORD', 'mirofish123')
        
        if not GRAPHITI_AVAILABLE:
            logger.error("Graphiti not installed. Run: uv pip install graphiti-core")
            raise ImportError("graphiti-core not available")
        
        # Initialize Graphiti connection
        try:
            self.graphiti = Graphiti(
                uri=self.neo4j_uri,
                user=self.neo4j_user,
                password=self.neo4j_password
            )
            # Initialize the graph schema
            self.graphiti.init_graph()
            logger.info(f"Graphiti initialized for graph_id={graph_id}")
        except Exception as e:
            logger.error(f"Failed to initialize Graphiti: {e}")
            raise
    
    def start(self):
        """Start the background processing thread"""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                logger.warning(f"GraphitiMemoryUpdater already running for {self.graph_id}")
                return
            
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._process_loop,
                name=f"GraphitiMemoryUpdater-{self.graph_id[:8]}",
                daemon=True
            )
            self._thread.start()
            logger.info(f"GraphitiMemoryUpdater started: graph_id={self.graph_id}")
    
    def stop(self):
        """Stop the background processing thread"""
        with self._lock:
            if self._thread is None:
                return
            
            logger.info(f"Stopping GraphitiMemoryUpdater for {self.graph_id}")
            self._stop_event.set()
            
            # Flush remaining batch
            if self._batch:
                try:
                    self._flush_batch()
                except Exception as e:
                    logger.error(f"Error flushing final batch: {e}")
            
            # Wait for thread to finish
            if self._thread.is_alive():
                self._thread.join(timeout=10.0)
            
            # Close Graphiti connection
            if self.graphiti:
                try:
                    self.graphiti.close()
                except Exception as e:
                    logger.warning(f"Error closing Graphiti connection: {e}")
            
            logger.info(f"GraphitiMemoryUpdater stopped: graph_id={self.graph_id}, "
                       f"pending={self._queue.qsize()}")
            self._thread = None
    
    def add_activity(self, activity: AgentActivity):
        """Add an agent activity to the processing queue"""
        if self._stop_event.is_set():
            logger.warning(f"Cannot add activity, updater is stopping: {activity.action_type}")
            return
        
        try:
            self._queue.put(activity, block=False)
        except:
            logger.warning(f"Queue full, dropping activity: {activity.action_type}")
    
    def add_activity_from_dict(self, data: Dict[str, Any], platform: str):
        """Convenience method to add activity from dict (same interface as Zep)"""
        activity = AgentActivity(
            platform=platform,
            agent_id=data.get("agent_id", 0),
            agent_name=data.get("agent_name", "Unknown"),
            action_type=data.get("action_type", "UNKNOWN"),
            action_args=data.get("action_args", {}),
            round_num=data.get("round_num", 0),
            timestamp=data.get("timestamp", datetime.now().isoformat())
        )
        self.add_activity(activity)
    
    def _process_loop(self):
        """Main processing loop - batch and send to Graphiti"""
        logger.info(f"Graphiti processing loop started for {self.graph_id}")
        
        while not self._stop_event.is_set():
            try:
                # Try to get activity from queue with timeout
                activity = self._queue.get(timeout=0.5)
                self._batch.append(activity)
            except Empty:
                # Timeout - check if we should flush due to time
                if self._batch and time.time() - self._last_batch_time > self.BATCH_TIMEOUT:
                    self._flush_batch()
                continue
            except Exception as e:
                logger.error(f"Error in processing loop: {e}")
                time.sleep(1.0)
                continue
            
            # Check if batch is full
            if len(self._batch) >= self.BATCH_SIZE:
                self._flush_batch()
        
        logger.info(f"Graphiti processing loop ended for {self.graph_id}")
    
    def _flush_batch(self):
        """Send batched activities to Graphiti"""
        if not self._batch:
            return
        
        activities = self._batch
        self._batch = []
        self._last_batch_time = time.time()
        
        if not self.graphiti:
            logger.warning("Graphiti not initialized, skipping batch")
            return
        
        try:
            # Group activities by agent for better context
            agent_groups: Dict[str, List[AgentActivity]] = {}
            for act in activities:
                key = f"{act.platform}_{act.agent_id}"
                if key not in agent_groups:
                    agent_groups[key] = []
                agent_groups[key].append(act)
            
            # Add each activity as an episode
            for agent_key, agent_acts in agent_groups.items():
                for i, act in enumerate(agent_acts):
                    episode_text = act.to_episode_text()
                    episode_name = f"{self.graph_id}_{act.platform}_{act.agent_id}_r{act.round_num}_{i}"
                    
                    try:
                        self.graphiti.add_episode(
                            name=episode_name,
                            episode_body=episode_text,
                            source=EpisodeType.message,
                            source_description=f"simulation_{act.platform}",
                            reference_time=datetime.fromisoformat(act.timestamp.replace('Z', '+00:00'))
                            if 'T' in act.timestamp else datetime.now()
                        )
                    except Exception as e:
                        logger.warning(f"Failed to add episode {episode_name}: {e}")
                        continue
            
            logger.info(f"Successfully sent {len(activities)} activities to Graphiti "
                       f"for graph {self.graph_id}")
        
        except Exception as e:
            logger.error(f"Error flushing batch to Graphiti: {e}")
            # Put activities back in queue for retry
            for act in activities:
                try:
                    self._queue.put(act, block=False)
                except:
                    pass


class GraphitiMemoryManager:
    """
    Manager class - matches ZepGraphMemoryManager interface
    """
    _updaters: Dict[str, GraphitiMemoryUpdater] = {}
    _stop_all_done = False
    
    @classmethod
    def create_updater(cls, simulation_id: str, graph_id: str) -> GraphitiMemoryUpdater:
        """Create and start a new memory updater"""
        updater = GraphitiMemoryUpdater(graph_id=graph_id)
        updater.start()
        cls._updaters[simulation_id] = updater
        return updater
    
    @classmethod
    def get_updater(cls, simulation_id: str) -> Optional[GraphitiMemoryUpdater]:
        """Get existing updater by simulation ID"""
        return cls._updaters.get(simulation_id)
    
    @classmethod
    def stop_updater(cls, simulation_id: str):
        """Stop and remove an updater"""
        updater = cls._updaters.pop(simulation_id, None)
        if updater:
            updater.stop()
    
    @classmethod
    def stop_all(cls):
        """Stop all updaters (cleanup on shutdown)"""
        if cls._stop_all_done:
            return
        cls._stop_all_done = True
        
        for simulation_id in list(cls._updaters.keys()):
            cls.stop_updater(simulation_id)
    
    @classmethod
    def get_status(cls, simulation_id: str) -> Dict[str, Any]:
        """Get updater status"""
        updater = cls._updaters.get(simulation_id)
        if not updater:
            return {"status": "not_found"}
        
        return {
            "status": "running" if updater._thread and updater._thread.is_alive() else "stopped",
            "graph_id": updater.graph_id,
            "queue_size": updater._queue.qsize(),
            "batch_pending": len(updater._batch)
        }


# Convenience function for testing
if __name__ == "__main__":
    # Test the adapter
    updater = GraphitiMemoryUpdater(graph_id="test_graph")
    updater.start()
    
    # Add test activity
    test_activity = AgentActivity(
        platform="twitter",
        agent_id=1,
        agent_name="TestUser",
        action_type="CREATE_POST",
        action_args={"content": "Testing Graphiti integration!"},
        round_num=1,
        timestamp=datetime.now().isoformat()
    )
    
    updater.add_activity(test_activity)
    time.sleep(2)
    updater.stop()
    print("Test completed!")
