"""
Favorite clients cache management for performance optimization.
Preloads and caches favorite client data for authenticated users.
"""
from django.core.cache import cache
from django.contrib.auth.signals import user_logged_in
from django.dispatch import receiver
from .models import UserFavoriteClient
from sales_app.models import Users


def get_user_favorite_cache_key(user_id):
    """Generate cache key for user's favorite clients."""
    return f"user_favorites_{user_id}"


def preload_user_favorites(user):
    """
    Preload and cache favorite clients for a user.
    Also cleans up any stale references to deleted clients.
    """
    try:
        # Get all favorite client IDs for this user
        favorite_client_ids = list(UserFavoriteClient.objects.filter(
            user=user
        ).values_list('client_id', flat=True))
        
        if not favorite_client_ids:
            # No favorites, cache empty list
            cache.set(get_user_favorite_cache_key(user.id), set(), timeout=3600)  # 1 hour
            return set()
        
        # Verify which clients still exist in the sales database
        existing_client_ids = set(Users.objects.filter(
            user_id__in=favorite_client_ids
        ).values_list('user_id', flat=True))
        
        # Find stale references (favorites for deleted clients)
        stale_client_ids = set(favorite_client_ids) - existing_client_ids
        
        # Clean up stale references
        if stale_client_ids:
            deleted_count = UserFavoriteClient.objects.filter(
                user=user,
                client_id__in=stale_client_ids
            ).delete()[0]
            print(f"Cleaned up {deleted_count} stale favorite record(s) for user {user.username}")
        
        # Cache the cleaned favorite client IDs
        cache.set(get_user_favorite_cache_key(user.id), existing_client_ids, timeout=3600)  # 1 hour
        
        print(f"Preloaded {len(existing_client_ids)} favorite clients for user {user.username}")
        return existing_client_ids
        
    except Exception as e:
        print(f"Error preloading favorites for user {user.username}: {e}")
        return set()


def get_user_favorites(user):
    """
    Get user's favorite client IDs from cache.
    Falls back to database if not cached.
    """
    cache_key = get_user_favorite_cache_key(user.id)
    cached_favorites = cache.get(cache_key)
    
    if cached_favorites is not None:
        return cached_favorites
    
    # Not cached, get from database and cache it
    return preload_user_favorites(user)


def get_user_favorites_fresh(user):
    """
    Get user's favorite client IDs directly from database, bypassing cache.
    Use this when you need the most up-to-date data.
    """
    try:
        # Get all favorite client IDs for this user directly from database
        favorite_client_ids = list(UserFavoriteClient.objects.filter(
            user=user
        ).values_list('client_id', flat=True))
        
        if not favorite_client_ids:
            return set()
        
        # Verify which clients still exist in the sales database
        existing_client_ids = set(Users.objects.filter(
            user_id__in=favorite_client_ids
        ).values_list('user_id', flat=True))
        
        return existing_client_ids
        
    except Exception as e:
        print(f"Error getting fresh favorites for user {user.username}: {e}")
        return set()


def invalidate_user_favorites_cache(user_id):
    """Invalidate the favorite cache for a specific user."""
    cache_key = get_user_favorite_cache_key(user_id)
    cache.delete(cache_key)
    # Also try to delete any related cache keys that might exist
    cache.delete(f"user_favorites_{user_id}_*")


@receiver(user_logged_in)
def on_user_login(sender, request, user, **kwargs):
    """
    Preload favorite clients when user logs in.
    """
    preload_user_favorites(user)
